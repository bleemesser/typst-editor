use serde::Serialize;
use typst::World;
use typst::WorldExt;
use typst::foundations::{NativeElement, Packed, StyleChain};
use typst::introspection::Introspector;
use typst::layout::{Frame, FrameItem, Point, Size, Transform};
use typst::model::{Destination, HeadingElem, OutlineNode};
use typst::syntax::{Span, SyntaxKind};
use typst_layout::{Page, PagedDocument};

use crate::sync;
use crate::world::{EditorWorld, path_of};

/// Text runs, links and images of one page.
#[derive(Serialize, Default)]
pub struct PageMeta {
    texts: Vec<TextRun>,
    links: Vec<LinkBox>,
    images: Vec<ImageBox>,
}

/// One heading of the document outline.
#[derive(Serialize)]
pub struct OutlineEntry {
    title: String,
    depth: usize,
    page: usize,
    y: f64,
    src: Option<(String, usize)>,
}

#[derive(Serialize)]
struct TextRun {
    s: String,
    x: f64,
    y: f64,
    w: f64,
    size: f64,
    font: String,
    angle: f64,
    src: Option<(String, usize)>,
}

#[derive(Serialize)]
struct LinkBox {
    x0: f64,
    y0: f64,
    x1: f64,
    y1: f64,
    #[serde(skip_serializing_if = "Option::is_none")]
    url: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    dest: Option<Dest>,
    #[serde(skip_serializing_if = "Option::is_none")]
    src: Option<(String, usize)>,
}

#[derive(Serialize)]
struct Dest {
    page: usize,
    x: f64,
    y: f64,
}

#[derive(Serialize)]
struct ImageBox {
    x0: f64,
    y0: f64,
    x1: f64,
    y1: f64,
    id: String,
    src: Option<(String, usize)>,
}

/// Collect the text runs, links and images of `page` in page coordinates.
pub fn page_meta(world: &EditorWorld, doc: &PagedDocument, page: &Page) -> PageMeta {
    let mut out = PageMeta::default();
    walk(world, doc, &page.frame, Transform::identity(), &mut out);
    out
}

/// List the bookmarked headings with their page, height and source position.
pub fn outline(world: &EditorWorld, doc: &PagedDocument) -> Vec<OutlineEntry> {
    let intro = doc.introspector();
    let elems = intro.query(&HeadingElem::ELEM.select());
    let flat: Vec<_> = elems
        .iter()
        .map(|elem| {
            let heading = elem.to_packed::<HeadingElem>().unwrap();
            let level = heading.resolve_level(StyleChain::default());
            let include = heading
                .bookmarked
                .get(StyleChain::default())
                .unwrap_or_else(|| heading.outlined.get(StyleChain::default()));
            (heading, level, include)
        })
        .collect();
    let tree = OutlineNode::build_tree(flat);
    let mut out = Vec::new();
    flatten(world, doc, &tree, 0, &mut out);
    out
}

fn flatten(
    world: &EditorWorld,
    doc: &PagedDocument,
    nodes: &[OutlineNode<&Packed<HeadingElem>>],
    depth: usize,
    out: &mut Vec<OutlineEntry>,
) {
    for node in nodes {
        let heading = node.entry;
        let pos = heading
            .location()
            .and_then(|loc| doc.introspector().position(loc));
        if let Some(pos) = pos {
            let text = heading.body.plain_text();
            let title = match &heading.numbers {
                Some(num) => format!("{num} {text}"),
                None => text.to_string(),
            };
            out.push(OutlineEntry {
                title,
                depth,
                page: pos.page.get() - 1,
                y: pos.point.y.to_pt(),
                src: span_src(world, heading.span(), None),
            });
        }
        flatten(world, doc, &node.children, depth + 1, out);
    }
}

fn walk(
    world: &EditorWorld,
    doc: &PagedDocument,
    frame: &Frame,
    ts: Transform,
    out: &mut PageMeta,
) {
    for (pos, item) in frame.items() {
        match item {
            FrameItem::Group(group) => {
                let inner = ts
                    .pre_concat(Transform::translate(pos.x, pos.y))
                    .pre_concat(group.transform);
                walk(world, doc, &group.frame, inner, out);
            }
            FrameItem::Text(text) => {
                let origin = pos.transform(ts);
                let scale = (ts.sx.get().powi(2) + ts.ky.get().powi(2)).sqrt();
                let src = text
                    .glyphs
                    .iter()
                    .find(|g| !g.span.0.is_detached())
                    .and_then(|g| span_src(world, g.span.0, Some(g.span.1)));
                out.texts.push(TextRun {
                    s: text.text.to_string(),
                    x: origin.x.to_pt(),
                    y: origin.y.to_pt(),
                    w: text.width().to_pt() * scale,
                    size: text.size.to_pt() * scale,
                    font: text.font.font().info().family.clone(),
                    angle: ts.ky.get().atan2(ts.sx.get()),
                    src,
                });
            }
            FrameItem::Link(dest, size) => {
                let (x0, y0, x1, y1) = bbox(*pos, *size, ts);
                let (url, dest, src) = match dest {
                    Destination::Url(url) => (Some(url.as_str().to_string()), None, None),
                    Destination::Position(p) => (None, Some(dest_of(p.page.get(), p.point)), None),
                    Destination::Location(loc) => match doc.introspector().position(*loc) {
                        Some(p) => (
                            None,
                            Some(dest_of(p.page.get(), p.point)),
                            sync::target_src(world, doc, *loc),
                        ),
                        None => continue,
                    },
                };
                out.links.push(LinkBox {
                    x0,
                    y0,
                    x1,
                    y1,
                    url,
                    dest,
                    src,
                });
            }
            FrameItem::Image(image, size, span) => {
                let (x0, y0, x1, y1) = bbox(*pos, *size, ts);
                let id = format!("{:032x}", typst::utils::hash128(image));
                let src = span_src(world, *span, None);
                out.images.push(ImageBox {
                    x0,
                    y0,
                    x1,
                    y1,
                    id,
                    src,
                });
            }
            FrameItem::Shape(..) | FrameItem::Tag(_) => {}
        }
    }
}

fn dest_of(page: usize, point: Point) -> Dest {
    Dest {
        page: page - 1,
        x: point.x.to_pt(),
        y: point.y.to_pt(),
    }
}

fn bbox(pos: Point, size: Size, ts: Transform) -> (f64, f64, f64, f64) {
    let corners = [
        pos,
        Point::new(pos.x + size.x, pos.y),
        Point::new(pos.x, pos.y + size.y),
        pos + size.to_point(),
    ]
    .map(|p| p.transform(ts));
    let xs = corners.map(|p| p.x.to_pt());
    let ys = corners.map(|p| p.y.to_pt());
    let min = |v: [f64; 4]| v.into_iter().fold(f64::INFINITY, f64::min);
    let max = |v: [f64; 4]| v.into_iter().fold(f64::NEG_INFINITY, f64::max);
    (min(xs), min(ys), max(xs), max(ys))
}

/// Resolve a span (plus an offset into a text node) to a path and UTF-16 offset.
fn span_src(world: &EditorWorld, span: Span, sub: Option<u16>) -> Option<(String, usize)> {
    let id = span.id()?;
    let byte = match sub {
        Some(off) => {
            let source = world.source(id).ok()?;
            let node = source.find(span)?;
            if matches!(node.kind(), SyntaxKind::Text | SyntaxKind::MathText) {
                let r = node.range();
                (r.start + usize::from(off)).min(r.end)
            } else {
                node.offset()
            }
        }
        None => world.range(span)?.start,
    };
    let offset = world.lines(id)?.byte_to_utf16(byte)?;
    Some((path_of(id), offset))
}
