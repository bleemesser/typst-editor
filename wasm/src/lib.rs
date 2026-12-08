mod meta;
mod sync;
mod world;

use serde::Serialize;
use typst::WorldExt;
use typst::diag::{Severity, SourceDiagnostic};
use typst::layout::{Abs, Point};
use typst::syntax::FileId;
use typst::utils::Scalar;
use typst_layout::PagedDocument;
use wasm_bindgen::prelude::*;

use crate::world::{EditorWorld, path_of, project_id};

/// Number of compiles a memoized result may go unused before eviction.
const EVICT_MAX_AGE: usize = 10;

/// Gap between pages in the merged SVG export.
const SVG_GAP_PT: f64 = 10.0;

/// Typst compiler, renderer and source mapper for the editor preview.
#[wasm_bindgen]
pub struct Engine {
    world: EditorWorld,
    doc: Option<PagedDocument>,
    index: Option<sync::SpanIndex>,
}

#[wasm_bindgen]
impl Engine {
    /// Create an engine with no fonts and an empty main document.
    #[wasm_bindgen(constructor)]
    pub fn new() -> Engine {
        Engine {
            world: EditorWorld::default(),
            doc: None,
            index: None,
        }
    }

    /// Replace the font set. Each entry may hold a font collection.
    pub fn set_fonts(&mut self, fonts: js_sys::Array) {
        let data = fonts
            .iter()
            .map(|v| js_sys::Uint8Array::new(&v).to_vec())
            .collect();
        self.world.set_fonts(data);
    }

    /// Add or replace a project file.
    pub fn set_file(&mut self, path: &str, bytes: &[u8]) -> Result<(), JsError> {
        self.world
            .set_file(path, bytes.to_vec())
            .map_err(|e| JsError::new(&e))
    }

    /// Remove one project file. An unknown path is a no-op.
    pub fn remove_file(&mut self, path: &str) -> Result<(), JsError> {
        self.world.remove_file(path).map_err(|e| JsError::new(&e))
    }

    /// Remove every project file.
    pub fn clear_files(&mut self) {
        self.world.clear_files();
    }

    /// Set the main document path and text.
    pub fn set_main(&mut self, path: &str, text: &str) -> Result<(), JsError> {
        self.world
            .set_main(path, text)
            .map_err(|e| JsError::new(&e))
    }

    /// Install `f(url) -> Uint8Array | number`, called synchronously for package archives.
    /// A number is the HTTP status of a failed request, or 0 when the request did not complete.
    pub fn set_package_fetcher(&mut self, f: js_sys::Function) {
        world::set_fetcher(Box::new(move |url: &str| {
            let out = f
                .call1(&JsValue::NULL, &JsValue::from_str(url))
                .map_err(|_| 0u16)?;
            match out.as_f64() {
                Some(status) => Err(status as u16),
                None if out.is_object() => Ok(js_sys::Uint8Array::new(&out).to_vec()),
                None => Err(0),
            }
        }));
    }

    /// Compile the main document. A failed compile keeps the last good document.
    pub fn compile(&mut self) -> Result<JsValue, JsError> {
        let warned = typst::compile::<PagedDocument>(&self.world);
        let mut diags: Vec<Diag> = warned.warnings.iter().map(|d| self.diag(d)).collect();
        let ok = match warned.output {
            Ok(doc) => {
                self.doc = Some(doc);
                self.index = None;
                true
            }
            Err(errors) => {
                diags.extend(errors.iter().map(|d| self.diag(d)));
                false
            }
        };
        comemo::evict(EVICT_MAX_AGE);
        let pages = self
            .doc
            .as_ref()
            .map(|doc| {
                doc.pages()
                    .iter()
                    .map(|p| PageInfo {
                        w: p.frame.width().to_pt(),
                        h: p.frame.height().to_pt(),
                        hash: format!("{:032x}", typst::utils::hash128(p)),
                    })
                    .collect()
            })
            .unwrap_or_default();
        to_js(&CompileResult {
            ok,
            pages,
            diagnostics: diags,
        })
    }

    /// Rasterize one page as straight RGBA: `{ width, height, data }`.
    pub fn render_page(&self, index: usize, pixel_per_pt: f64) -> Result<JsValue, JsError> {
        let page = self.page(index)?;
        let opts = typst_render::RenderOptions {
            pixel_per_pt: Scalar::new(pixel_per_pt),
            render_bleed: false,
        };
        let pixmap = typst_render::render(page, &opts);
        let (width, height) = (pixmap.width(), pixmap.height());
        let mut data = pixmap.take();
        unpremultiply(&mut data);
        let out = js_sys::Object::new();
        let clamped = js_sys::Uint8ClampedArray::new_with_length(data.len() as u32);
        clamped.copy_from(&data);
        js_sys::Reflect::set(&out, &"width".into(), &width.into()).ok();
        js_sys::Reflect::set(&out, &"height".into(), &height.into()).ok();
        js_sys::Reflect::set(&out, &"data".into(), &clamped).ok();
        Ok(out.into())
    }

    /// Return text runs, links and images of one page.
    pub fn page_meta(&self, index: usize) -> Result<JsValue, JsError> {
        let doc = self.doc()?;
        let page = self.page(index)?;
        to_js(&meta::page_meta(&self.world, doc, page))
    }

    /// Return the bookmarked headings in document order.
    pub fn outline(&self) -> Result<JsValue, JsError> {
        to_js(&meta::outline(&self.world, self.doc()?))
    }

    /// Map a click (page points) to the source that printed it, or to the nearest text.
    pub fn click(&self, page: usize, x: f64, y: f64) -> Result<JsValue, JsError> {
        let page = self.page(page)?;
        let at = Point::new(Abs::pt(x), Abs::pt(y));
        match sync::click(&self.world, page, at) {
            Some(out) => to_js(&out),
            None => Ok(JsValue::NULL),
        }
    }

    /// Map a cursor (UTF-16 offset) in a source file to page positions of the nearest printed text.
    pub fn locate(&mut self, path: &str, offset: usize) -> Result<JsValue, JsError> {
        let id = file_id(path)?;
        let Ok(source) = typst::World::source(&self.world, id) else {
            return to_js(&Vec::<sync::Spot>::new());
        };
        let byte = source
            .lines()
            .utf16_to_byte(offset)
            .unwrap_or(source.text().len());
        if self.index.is_none() {
            self.index = Some(sync::SpanIndex::build(self.doc()?));
        }
        to_js(&self.index.as_ref().unwrap().locate(&source, byte))
    }

    /// Export the last good document as PDF.
    pub fn pdf(&self) -> Result<Vec<u8>, JsError> {
        typst_pdf::pdf(self.doc()?, &typst_pdf::PdfOptions::default())
            .map_err(|errs| JsError::new(&join_messages(&errs)))
    }

    /// Export all pages stacked into one SVG.
    pub fn svg_merged(&self) -> Result<String, JsError> {
        Ok(typst_svg::svg_merged(
            self.doc()?,
            &typst_svg::SvgOptions::default(),
            Abs::pt(SVG_GAP_PT),
        ))
    }
}

impl Default for Engine {
    fn default() -> Self {
        Self::new()
    }
}

impl Engine {
    fn doc(&self) -> Result<&PagedDocument, JsError> {
        self.doc.as_ref().ok_or_else(|| JsError::new("no document"))
    }

    fn page(&self, index: usize) -> Result<&typst_layout::Page, JsError> {
        self.doc()?
            .pages()
            .get(index)
            .ok_or_else(|| JsError::new("page out of range"))
    }

    fn diag(&self, d: &SourceDiagnostic) -> Diag {
        let id = d.span.id();
        let range = id.and_then(|id| {
            let r = self.world.range(d.span)?;
            let lines = self.world.lines(id)?;
            let at = |b: usize| -> Option<(usize, usize)> {
                let line = lines.byte_to_line(b)?;
                let start = lines.line_to_byte(line)?;
                Some((line, lines.byte_to_utf16(b)? - lines.byte_to_utf16(start)?))
            };
            let (sl, sc) = at(r.start)?;
            let (el, ec) = at(r.end)?;
            Some([sl, sc, el, ec])
        });
        Diag {
            severity: match d.severity {
                Severity::Error => "error",
                Severity::Warning => "warning",
            },
            message: d.message.to_string(),
            path: id.map(path_of),
            range,
            hints: d.hints.iter().map(|h| h.v.to_string()).collect(),
        }
    }
}

#[derive(Serialize)]
struct CompileResult {
    ok: bool,
    pages: Vec<PageInfo>,
    diagnostics: Vec<Diag>,
}

#[derive(Serialize)]
struct PageInfo {
    w: f64,
    h: f64,
    hash: String,
}

#[derive(Serialize)]
struct Diag {
    severity: &'static str,
    message: String,
    path: Option<String>,
    range: Option<[usize; 4]>,
    hints: Vec<String>,
}

fn to_js<T: Serialize>(value: &T) -> Result<JsValue, JsError> {
    let ser = serde_wasm_bindgen::Serializer::new().serialize_maps_as_objects(true);
    value
        .serialize(&ser)
        .map_err(|e| JsError::new(&e.to_string()))
}

fn file_id(path: &str) -> Result<FileId, JsError> {
    project_id(path).map_err(|e| JsError::new(&e))
}

fn join_messages(errs: &[SourceDiagnostic]) -> String {
    errs.iter()
        .map(|e| e.message.as_str())
        .collect::<Vec<_>>()
        .join("; ")
}

fn unpremultiply(data: &mut [u8]) {
    for px in data.as_chunks_mut::<4>().0 {
        let a = px[3] as u32;
        if a != 0 && a != 255 {
            for c in &mut px[..3] {
                *c = ((*c as u32 * 255 + a / 2) / a).min(255) as u8;
            }
        }
    }
}
