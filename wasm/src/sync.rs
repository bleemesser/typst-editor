use serde::Serialize;
use typst::World;
use typst::WorldExt;
use typst::introspection::{Introspector, Location, Tag};
use typst::layout::{Abs, Frame, FrameItem, Point, Size, Transform};
use typst::syntax::{FileId, LinkedNode, Side, Source, Span, SyntaxKind, ast};
use typst::text::TextItem;
use typst::visualize::{Curve, Geometry, Shape};
use typst_layout::{Page, PagedDocument};

use crate::world::{EditorWorld, is_project, path_of};

/// Vertical distance (pt) that still counts as one row of text.
const ROW_GRACE_PT: f64 = 1.0;

/// Weight of a horizontal gap against a vertical one when free space picks its text.
const X_WEIGHT: f64 = 3.0;

/// Weight of the gap to text below a click: blank space mostly ends the text above it.
const BELOW_WEIGHT: f64 = 3.0;

/// Score offset that puts every run on the clicked row ahead of the others.
const OFF_ROW: f64 = 1e5;

/// Extra distance (pt) for text without a span of its own (list markers, numbers).
const OWNED_PENALTY_PT: f64 = 60.0;

/// Source spot behind a click on the page.
#[derive(Serialize)]
pub struct ClickOut {
    path: String,
    offset: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    generated: Option<Generated>,
}

/// Text that code printed: the clicked word and where to look for its literal.
#[derive(Serialize)]
pub struct Generated {
    word: String,
    text: String,
    call: Option<String>,
    lo: Option<usize>,
    hi: Option<usize>,
}

/// Page position of a source spot.
#[derive(Serialize)]
pub struct Spot {
    page: usize,
    x: f64,
    y: f64,
}

/// Every printed span of the document, sorted for cursor lookups.
#[derive(Default)]
pub struct SpanIndex {
    entries: Vec<Entry>,
}

struct Entry {
    file: u16,
    num: u64,
    off: u16,
    page: usize,
    x: f64,
    y: f64,
}

struct Run<'a> {
    text: &'a TextItem,
    ts: Transform,
    owner: Span,
}

enum ObjKind<'a> {
    Image(Size),
    Shape(&'a Shape),
}

struct Obj<'a> {
    kind: ObjKind<'a>,
    ts: Transform,
    span: Span,
}

#[derive(Default)]
struct Scene<'a> {
    runs: Vec<Run<'a>>,
    objs: Vec<Obj<'a>>,
}

struct Hit {
    id: FileId,
    byte: usize,
    generated: Option<Generated>,
}

/// Map a click (page points) to the source spot that printed it, or the nearest text.
pub fn click(world: &EditorWorld, page: &Page, at: Point) -> Option<ClickOut> {
    let mut scene = Scene::default();
    collect(
        &page.frame,
        Transform::identity(),
        &mut Vec::new(),
        &mut scene,
    );
    let hit = direct_text(world, &scene, at)
        .or_else(|| direct_object(world, &scene, at))
        .or_else(|| nearest_text(world, &scene, at))?;
    let offset = world.lines(hit.id)?.byte_to_utf16(hit.byte)?;
    Some(ClickOut {
        path: path_of(hit.id),
        offset,
        generated: hit.generated,
    })
}

impl SpanIndex {
    /// Index the printed spans of every page.
    pub fn build(doc: &PagedDocument) -> Self {
        let mut entries = Vec::new();
        for (pi, page) in doc.pages().iter().enumerate() {
            let mut scene = Scene::default();
            collect(
                &page.frame,
                Transform::identity(),
                &mut Vec::new(),
                &mut scene,
            );
            for run in &scene.runs {
                let size = run.text.size.to_pt() * scale(run.ts);
                let mut x = 0.0;
                let mut last = None;
                for g in &run.text.glyphs {
                    if last != Some(g.span.0)
                        && let Some((file, num)) = numbered(g.span.0)
                    {
                        let p = Point::new(Abs::pt(x), Abs::zero()).transform(run.ts);
                        entries.push(Entry {
                            file,
                            num,
                            off: g.span.1,
                            page: pi,
                            x: p.x.to_pt(),
                            y: p.y.to_pt() - size * 0.35,
                        });
                    }
                    last = Some(g.span.0);
                    x += g.x_advance.at(run.text.size).to_pt();
                }
            }
            for obj in &scene.objs {
                let Some((file, num)) = numbered(obj.span) else {
                    continue;
                };
                let mid = match obj.kind {
                    ObjKind::Image(size) => Point::new(size.x / 2.0, size.y / 2.0),
                    ObjKind::Shape(shape) => {
                        let r = shape.bbox(false);
                        Point::new((r.min.x + r.max.x) / 2.0, (r.min.y + r.max.y) / 2.0)
                    }
                };
                let c = mid.transform(obj.ts);
                entries.push(Entry {
                    file,
                    num,
                    off: 0,
                    page: pi,
                    x: c.x.to_pt(),
                    y: c.y.to_pt(),
                });
            }
        }
        entries.sort_by_key(|e| (e.file, e.num, e.off));
        Self { entries }
    }

    /// Page spots of the printed text nearest to a cursor (byte offset) in `source`.
    pub fn locate(&self, source: &Source, cursor: usize) -> Vec<Spot> {
        let Some(file) = file_raw(source.id()) else {
            return Vec::new();
        };
        let lo = self.entries.partition_point(|e| e.file < file);
        let hi = self.entries.partition_point(|e| e.file <= file);
        let list = &self.entries[lo..hi];
        if list.is_empty() {
            return Vec::new();
        }
        let root = LinkedNode::new(source.root());
        let is_text = |n: &LinkedNode| matches!(n.kind(), SyntaxKind::Text | SyntaxKind::MathText);
        let Some(leaf) = root
            .leaf_at(cursor, Side::Before)
            .filter(is_text)
            .or_else(|| {
                root.leaf_at(cursor, Side::After)
                    .filter(|n| !n.kind().is_trivia())
            })
            .or_else(|| root.leaf_at(cursor, Side::Before))
            .or_else(|| root.leaf_at(cursor, Side::After))
        else {
            return Vec::new();
        };
        let Some((_, at)) = numbered(leaf.span()) else {
            return Vec::new();
        };
        let mut node = Some(leaf.clone());
        while let Some(n) = node {
            if let Some((_, a)) = numbered(n.span()) {
                let b = upper(&n);
                let s = list.partition_point(|e| e.num < a);
                let t = list.partition_point(|e| e.num < b);
                if s < t {
                    let pick = pick(
                        &list[s..t],
                        at,
                        is_text(&leaf).then(|| cursor - leaf.offset()),
                    );
                    return list[s..t]
                        .iter()
                        .filter(|e| e.num == pick.0 && e.off == pick.1)
                        .map(|e| Spot {
                            page: e.page,
                            x: e.x,
                            y: e.y,
                        })
                        .collect();
                }
            }
            node = n.parent().cloned();
        }
        Vec::new()
    }
}

/// Source of the element at a link target.
pub fn target_src(
    world: &EditorWorld,
    doc: &PagedDocument,
    loc: Location,
) -> Option<(String, usize)> {
    let elem = doc
        .introspector()
        .query_first(&typst::foundations::Selector::Location(loc))?;
    let span = elem.span();
    let id = span.id().filter(|id| is_project(*id))?;
    let byte = world.range(span)?.start;
    Some((path_of(id), world.lines(id)?.byte_to_utf16(byte)?))
}

fn pick(list: &[Entry], at: u64, inner: Option<usize>) -> (u64, u16) {
    if let Some(rel) = inner {
        let same: Vec<&Entry> = list.iter().filter(|e| e.num == at).collect();
        if !same.is_empty() {
            let best = same
                .iter()
                .filter(|e| usize::from(e.off) <= rel)
                .max_by_key(|e| e.off)
                .or_else(|| same.iter().min_by_key(|e| e.off))
                .unwrap();
            return (best.num, best.off);
        }
    }
    let e = list
        .iter()
        .find(|e| e.num >= at)
        .unwrap_or_else(|| list.last().unwrap());
    (e.num, e.off)
}

fn upper(node: &LinkedNode) -> u64 {
    let mut n = node.clone();
    loop {
        if let Some(s) = n.next_sibling_with_trivia()
            && let Some((_, num)) = numbered(s.span())
        {
            return num;
        }
        match n.parent() {
            Some(p) => n = p.clone(),
            None => return u64::MAX,
        }
    }
}

fn file_raw(id: FileId) -> Option<u16> {
    is_project(id).then(|| id.into_raw().get())
}

/// File and span number of a numbered span in a project file.
fn numbered(span: Span) -> Option<(u16, u64)> {
    const NUMBER_MASK: u64 = (1 << 48) - 1;
    const RANGE_BASE: u64 = (1 << 47) + (1 << 46);
    let file = file_raw(span.id()?)?;
    let num = span.into_raw().get() & NUMBER_MASK;
    (num < RANGE_BASE).then_some((file, num))
}

fn scale(ts: Transform) -> f64 {
    (ts.sx.get().powi(2) + ts.ky.get().powi(2)).sqrt()
}

fn upright(ts: Transform) -> bool {
    ts.kx.get().abs() < 1e-6 && ts.ky.get().abs() < 1e-6 && ts.sx.get() > 0.0 && ts.sy.get() > 0.0
}

fn collect<'a>(
    frame: &'a Frame,
    ts: Transform,
    tags: &mut Vec<(Option<Location>, Span)>,
    out: &mut Scene<'a>,
) {
    for (pos, item) in frame.items() {
        let here = ts.pre_concat(Transform::translate(pos.x, pos.y));
        match item {
            FrameItem::Group(group) => {
                collect(&group.frame, here.pre_concat(group.transform), tags, out)
            }
            FrameItem::Text(text) => {
                let owner = tags
                    .iter()
                    .rev()
                    .map(|t| t.1)
                    .find(|s| s.id().is_some_and(is_project))
                    .unwrap_or(Span::detached());
                out.runs.push(Run {
                    text,
                    ts: here,
                    owner,
                });
            }
            FrameItem::Image(_, size, span) => out.objs.push(Obj {
                kind: ObjKind::Image(*size),
                ts: here,
                span: *span,
            }),
            FrameItem::Shape(shape, span) => out.objs.push(Obj {
                kind: ObjKind::Shape(shape),
                ts: here,
                span: *span,
            }),
            FrameItem::Tag(Tag::Start(elem, _)) => tags.push((elem.location(), elem.span())),
            FrameItem::Tag(Tag::End(loc, ..)) => {
                if let Some(i) = tags.iter().rposition(|t| t.0 == Some(*loc)) {
                    tags.truncate(i);
                }
            }
            FrameItem::Link(..) => {}
        }
    }
}

fn metrics(text: &TextItem) -> (f64, f64) {
    let m = text.font.metrics();
    let size = text.size.to_pt();
    let asc = m.ascender.get().max(0.5) * size;
    let desc = (-m.descender.get()).max(0.1) * size;
    (asc, desc)
}

fn local(ts: Transform, at: Point) -> Option<Point> {
    Some(at.transform_inf(ts.invert()?))
}

fn direct_text(world: &EditorWorld, scene: &Scene, at: Point) -> Option<Hit> {
    for (ri, run) in scene.runs.iter().enumerate().rev() {
        let Some(p) = local(run.ts, at) else { continue };
        let (asc, desc) = metrics(run.text);
        let (x, y) = (p.x.to_pt(), p.y.to_pt());
        if y < -asc || y > desc || x < 0.0 {
            continue;
        }
        let mut start = 0.0;
        for (gi, g) in run.text.glyphs.iter().enumerate() {
            let w = g.x_advance.at(run.text.size).to_pt();
            if x <= start + w {
                if let Some(hit) = resolve(world, scene, ri, gi, x > start + w / 2.0) {
                    return Some(hit);
                }
                break;
            }
            start += w;
        }
    }
    None
}

fn direct_object(world: &EditorWorld, scene: &Scene, at: Point) -> Option<Hit> {
    for obj in scene.objs.iter().rev() {
        let Some(id) = obj.span.id().filter(|id| is_project(*id)) else {
            continue;
        };
        let Some(p) = local(obj.ts, at) else { continue };
        let inside = match obj.kind {
            ObjKind::Image(size) => in_rect(p, size),
            ObjKind::Shape(shape) => shape_contains(shape, p),
        };
        if inside {
            return Some(Hit {
                id,
                byte: world.range(obj.span)?.start,
                generated: None,
            });
        }
    }
    None
}

fn in_rect(p: Point, size: Size) -> bool {
    p.x >= Abs::zero() && p.y >= Abs::zero() && p.x <= size.x && p.y <= size.y
}

fn shape_contains(shape: &Shape, p: Point) -> bool {
    let curve = match &shape.geometry {
        Geometry::Line(to) => Curve(vec![typst::visualize::CurveItem::Line(*to)]),
        Geometry::Rect(size) => Curve::rect(*size),
        Geometry::Curve(curve) => curve.clone(),
    };
    (shape.fill.is_some()
        && !matches!(shape.geometry, Geometry::Line(_))
        && curve.contains(shape.fill_rule, p))
        || shape
            .stroke
            .as_ref()
            .is_some_and(|s| !s.thickness.approx_empty() && curve.stroke_contains(s, p))
}

/// Free space: the text on the same row, else the nearest text above, else below.
fn nearest_text(world: &EditorWorld, scene: &Scene, at: Point) -> Option<Hit> {
    let (cx, cy) = (at.x.to_pt(), at.y.to_pt());
    let mut cands: Vec<(f64, usize)> = Vec::new();
    for (ri, run) in scene.runs.iter().enumerate() {
        if !upright(run.ts) || run.text.text.trim().is_empty() {
            continue;
        }
        let (asc, desc) = metrics(run.text);
        let k = run.ts.sy.get();
        let o = Point::zero().transform(run.ts);
        let (x0, x1) = (
            o.x.to_pt(),
            o.x.to_pt() + run.text.width().to_pt() * run.ts.sx.get(),
        );
        let (top, bot) = (o.y.to_pt() - asc * k, o.y.to_pt() + desc * k);
        let dx = if cx < x0 {
            x0 - cx
        } else if cx > x1 {
            cx - x1
        } else {
            0.0
        };
        let owned = run.text.glyphs.iter().all(|g| usable(g.span.0).is_none());
        let penalty = if owned { OWNED_PENALTY_PT } else { 0.0 };
        let score = if cy >= top - ROW_GRACE_PT && cy <= bot + ROW_GRACE_PT {
            dx + penalty
        } else if bot < cy {
            OFF_ROW + (cy - bot) + X_WEIGHT * dx + penalty
        } else {
            OFF_ROW + BELOW_WEIGHT * (top - cy) + X_WEIGHT * dx + penalty
        };
        cands.push((score, ri));
    }
    cands.sort_by(|a, b| a.0.total_cmp(&b.0));
    for (_, ri) in cands {
        let run = &scene.runs[ri];
        let o = Point::zero().transform(run.ts);
        let x = (cx - o.x.to_pt()) / run.ts.sx.get();
        let n = run.text.glyphs.len();
        let mut start = 0.0;
        let mut pick = (n.saturating_sub(1), true);
        if x <= 0.0 {
            pick = (0, false);
        } else {
            for (gi, g) in run.text.glyphs.iter().enumerate() {
                let w = g.x_advance.at(run.text.size).to_pt();
                if x <= start + w {
                    pick = (gi, x > start + w / 2.0);
                    break;
                }
                start += w;
            }
        }
        if let Some(hit) = resolve(world, scene, ri, pick.0, pick.1) {
            return Some(hit);
        }
    }
    None
}

fn usable(span: Span) -> Option<FileId> {
    span.id().filter(|id| is_project(*id))
}

/// Glyph `gi` of run `ri` -> its source byte (right: behind the glyph).
fn resolve(world: &EditorWorld, scene: &Scene, ri: usize, gi: usize, right: bool) -> Option<Hit> {
    let run = &scene.runs[ri];
    let g = run.text.glyphs.get(gi)?;
    let (span, off) = g.span;
    let owner = || {
        let id = usable(run.owner)?;
        Some(Hit {
            id,
            byte: world.range(run.owner)?.start,
            generated: None,
        })
    };
    let Some(id) = usable(span) else {
        return owner();
    };
    let source = world.source(id).ok()?;
    let word = word_at(&run.text.text, g.range());
    let Some(node) = source.find(span) else {
        let r = world.range(span)?;
        return Some(Hit {
            id,
            byte: (r.start + usize::from(off)).min(r.end),
            generated: None,
        });
    };
    let exact = |byte: usize| {
        Some(Hit {
            id,
            byte,
            generated: None,
        })
    };
    match node.kind() {
        SyntaxKind::Text | SyntaxKind::MathText => {
            let r = node.range();
            let mut byte = r.start + usize::from(off);
            if right {
                byte += g.range().len();
            }
            exact(byte.min(r.end))
        }
        SyntaxKind::Raw => {
            let line = run.text.text.trim_end();
            let base = node.offset();
            let hay = &source.text()[node.range()];
            match (!line.trim().is_empty()).then(|| hay.find(line)).flatten() {
                Some(k) => exact(base + k + g.range().start.min(line.len())),
                None => exact(base),
            }
        }
        SyntaxKind::Str => {
            if !word.is_empty()
                && let Some(k) = source.text()[node.range()].find(word.as_str())
            {
                return exact(node.offset() + k);
            }
            owner().or_else(|| exact(node.offset()))
        }
        SyntaxKind::MathIdent
        | SyntaxKind::MathShorthand
        | SyntaxKind::MathPrimes
        | SyntaxKind::Shorthand
        | SyntaxKind::Escape
        | SyntaxKind::SmartQuote
        | SyntaxKind::Space
        | SyntaxKind::Linebreak
        | SyntaxKind::Math
        | SyntaxKind::Equation => exact(node.offset()),
        _ => {
            let call = node.cast::<ast::FuncCall>().and_then(|c| match c.callee() {
                ast::Expr::Ident(i) => Some(i.get().to_string()),
                ast::Expr::FieldAccess(f) => Some(f.field().get().to_string()),
                _ => None,
            });
            let (lo, hi) = neighbours(world, scene, ri, id);
            let utf16 = |b: usize| world.lines(id)?.byte_to_utf16(b);
            Some(Hit {
                id,
                byte: node.offset(),
                generated: Some(Generated {
                    word,
                    text: run.text.text.to_string(),
                    call,
                    lo: lo.and_then(utf16),
                    hi: hi.and_then(utf16),
                }),
            })
        }
    }
}

/// Source bytes of the nearest literal text printed before and after run `ri` in file `id`.
fn neighbours(
    world: &EditorWorld,
    scene: &Scene,
    ri: usize,
    id: FileId,
) -> (Option<usize>, Option<usize>) {
    let literal = |run: &Run| -> Option<usize> {
        let g = run.text.glyphs.iter().find(|g| g.span.0.id() == Some(id))?;
        let source = world.source(id).ok()?;
        let node = source.find(g.span.0)?;
        matches!(node.kind(), SyntaxKind::Text).then(|| node.offset() + usize::from(g.span.1))
    };
    let lo = scene.runs[..ri].iter().rev().find_map(literal);
    let hi = scene.runs[ri + 1..].iter().find_map(literal);
    (lo, hi)
}

fn word_at(text: &str, range: std::ops::Range<usize>) -> String {
    let is_w = |c: char| c.is_alphanumeric();
    let start = text[..range.start.min(text.len())]
        .char_indices()
        .rev()
        .take_while(|(_, c)| is_w(*c))
        .last()
        .map_or(range.start.min(text.len()), |(i, _)| i);
    let end = text[range.start.min(text.len())..]
        .char_indices()
        .find(|(_, c)| !is_w(*c))
        .map_or(text.len(), |(i, _)| range.start.min(text.len()) + i);
    text[start..end].to_string()
}
