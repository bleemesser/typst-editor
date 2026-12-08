use std::collections::HashMap;
use std::io::Read;
use std::sync::Mutex;

use typst::diag::{FileError, FileResult, PackageError};
use typst::foundations::{Bytes, Datetime, Duration};
use typst::syntax::package::PackageSpec;
use typst::syntax::{FileId, Lines, RootedPath, Source, VirtualPath, VirtualRoot};
use typst::text::{Font, FontBook};
use typst::utils::LazyHash;
use typst::{Library, LibraryExt, World};
use typst_ide::IdeWorld;

/// Files of one unpacked package, keyed by path inside the package.
type PackageFiles = HashMap<String, Bytes>;

/// Fetch a URL synchronously. `Err` holds the HTTP status, or 0 when the request failed.
pub type Fetcher = Box<dyn Fn(&str) -> Result<Vec<u8>, u16>>;

thread_local! {
    static FETCHER: std::cell::RefCell<Option<Fetcher>> = const { std::cell::RefCell::new(None) };
}

/// Install the package fetcher used by every engine in this thread.
pub fn set_fetcher(f: Fetcher) {
    FETCHER.with(|cell| *cell.borrow_mut() = Some(f));
}

/// The compilation environment: fonts, project files, the main source and packages.
pub struct EditorWorld {
    library: LazyHash<Library>,
    book: LazyHash<FontBook>,
    fonts: Vec<Font>,
    main: FileId,
    main_source: Source,
    main_bytes: Mutex<Option<Bytes>>,
    sources: HashMap<FileId, Source>,
    files: HashMap<FileId, Bytes>,
    packages: Mutex<HashMap<PackageSpec, Result<PackageFiles, PackageError>>>,
    package_sources: Mutex<HashMap<FileId, Source>>,
}

impl Default for EditorWorld {
    fn default() -> Self {
        let main = project_id("main.typ").expect("valid default path");
        Self {
            library: LazyHash::new(Library::builder().build()),
            book: LazyHash::new(FontBook::new()),
            fonts: Vec::new(),
            main,
            main_source: Source::new(main, String::new()),
            main_bytes: Mutex::new(None),
            sources: HashMap::new(),
            files: HashMap::new(),
            packages: Mutex::new(HashMap::new()),
            package_sources: Mutex::new(HashMap::new()),
        }
    }
}

impl EditorWorld {
    /// Replace the font set with the faces found in `data`.
    pub fn set_fonts(&mut self, data: Vec<Vec<u8>>) {
        let fonts: Vec<Font> = data
            .into_iter()
            .flat_map(|d| Font::iter(Bytes::new(d)))
            .collect();
        self.book = LazyHash::new(FontBook::from_fonts(&fonts));
        self.fonts = fonts;
    }

    /// Add or replace a project file. Text `.typ` files also become sources.
    pub fn set_file(&mut self, path: &str, bytes: Vec<u8>) -> Result<(), String> {
        let id = project_id(path)?;
        if path.ends_with(".typ")
            && let Ok(text) = std::str::from_utf8(&bytes)
        {
            match self.sources.get_mut(&id) {
                Some(src) => {
                    src.replace(text);
                }
                None => {
                    self.sources.insert(id, Source::new(id, text.to_string()));
                }
            }
        } else {
            self.sources.remove(&id);
        }
        self.files.insert(id, Bytes::new(bytes));
        Ok(())
    }

    /// Remove one project file.
    pub fn remove_file(&mut self, path: &str) -> Result<(), String> {
        let id = project_id(path)?;
        self.sources.remove(&id);
        self.files.remove(&id);
        Ok(())
    }

    /// Remove every project file.
    pub fn clear_files(&mut self) {
        self.sources.clear();
        self.files.clear();
    }

    /// Set the main document. An unchanged path reparses incrementally.
    pub fn set_main(&mut self, path: &str, text: &str) -> Result<(), String> {
        let id = project_id(path)?;
        *self.main_bytes.lock().unwrap() = None;
        if id == self.main {
            self.main_source.replace(text);
        } else {
            self.main = id;
            self.main_source = Source::new(id, text.to_string());
        }
        Ok(())
    }

    /// Return the line table of any text file the world knows.
    pub fn lines(&self, id: FileId) -> Option<Lines<String>> {
        if let Ok(src) = self.source(id) {
            return Some(src.lines().clone());
        }
        let bytes = self.file(id).ok()?;
        let text = std::str::from_utf8(bytes.as_slice()).ok()?;
        Some(Lines::new(text.to_string()))
    }

    fn package_file(&self, spec: &PackageSpec, path: &str) -> FileResult<Bytes> {
        let mut cache = self.packages.lock().unwrap();
        if !cache.contains_key(spec) {
            let loaded = load_package(spec);
            // a network failure is retried on the next compile, a missing package is not
            if let Err(PackageError::NetworkFailed(_)) = loaded {
                return Err(FileError::Package(loaded.unwrap_err()));
            }
            cache.insert(spec.clone(), loaded);
        }
        match &cache[spec] {
            Ok(files) => files
                .get(path)
                .cloned()
                .ok_or_else(|| FileError::NotFound(path.into())),
            Err(err) => Err(FileError::Package(err.clone())),
        }
    }
}

impl World for EditorWorld {
    fn library(&self) -> &LazyHash<Library> {
        &self.library
    }

    fn book(&self) -> &LazyHash<FontBook> {
        &self.book
    }

    fn main(&self) -> FileId {
        self.main
    }

    fn source(&self, id: FileId) -> FileResult<Source> {
        if id == self.main {
            return Ok(self.main_source.clone());
        }
        if let Some(src) = self.sources.get(&id) {
            return Ok(src.clone());
        }
        if package_of(id).is_some() {
            if let Some(src) = self.package_sources.lock().unwrap().get(&id) {
                return Ok(src.clone());
            }
            let bytes = self.file(id)?;
            let text = std::str::from_utf8(bytes.as_slice()).map_err(|_| FileError::InvalidUtf8)?;
            let src = Source::new(id, text.to_string());
            self.package_sources.lock().unwrap().insert(id, src.clone());
            return Ok(src);
        }
        if self.files.contains_key(&id) {
            return Err(FileError::NotSource);
        }
        Err(FileError::NotFound(id.vpath().get_without_slash().into()))
    }

    fn file(&self, id: FileId) -> FileResult<Bytes> {
        if id == self.main {
            let mut cached = self.main_bytes.lock().unwrap();
            return Ok(cached
                .get_or_insert_with(|| Bytes::from_string(self.main_source.text().to_string()))
                .clone());
        }
        if let Some(spec) = package_of(id) {
            return self.package_file(spec, id.vpath().get_without_slash());
        }
        self.files
            .get(&id)
            .cloned()
            .ok_or_else(|| FileError::NotFound(id.vpath().get_without_slash().into()))
    }

    fn font(&self, index: usize) -> Option<Font> {
        self.fonts.get(index).cloned()
    }

    fn today(&self, offset: Option<Duration>) -> Option<Datetime> {
        let now = js_sys::Date::new_0();
        let (y, m, d) = match offset {
            None => (now.get_full_year(), now.get_month(), now.get_date()),
            Some(off) => {
                let ms = now.get_time() + off.seconds() * 1000.0;
                let t = js_sys::Date::new(&ms.into());
                (t.get_utc_full_year(), t.get_utc_month(), t.get_utc_date())
            }
        };
        Datetime::from_ymd(y as i32, (m + 1) as u8, d as u8)
    }
}

impl IdeWorld for EditorWorld {
    fn upcast(&self) -> &dyn World {
        self
    }
}

/// Intern a project path such as `chapters/a.typ`.
pub fn project_id(path: &str) -> Result<FileId, String> {
    let vpath = VirtualPath::new(path.trim_start_matches('/')).map_err(|e| e.to_string())?;
    Ok(RootedPath::new(VirtualRoot::Project, vpath).intern())
}

/// Name a file for JS: a project path, or `@ns/name:ver/path` inside a package.
pub fn path_of(id: FileId) -> String {
    let inner = id.vpath().get_without_slash();
    match package_of(id) {
        Some(spec) => format!("{spec}/{inner}"),
        None => inner.to_string(),
    }
}

/// Whether a file belongs to the project (not to a package).
pub fn is_project(id: FileId) -> bool {
    package_of(id).is_none()
}

fn package_of(id: FileId) -> Option<&'static PackageSpec> {
    match id.get().root() {
        VirtualRoot::Package(spec) => Some(spec),
        VirtualRoot::Project => None,
    }
}

fn load_package(spec: &PackageSpec) -> Result<PackageFiles, PackageError> {
    if spec.namespace != "preview" {
        return Err(PackageError::NotFound(spec.clone()));
    }
    let url = format!(
        "https://packages.typst.org/preview/{}-{}.tar.gz",
        spec.name, spec.version
    );
    let data = FETCHER
        .with(|cell| cell.borrow().as_ref().map(|f| f(&url)))
        .ok_or_else(|| PackageError::NetworkFailed(Some("no package fetcher".into())))?
        .map_err(|status| match status {
            404 => PackageError::NotFound(spec.clone()),
            0 => PackageError::NetworkFailed(None),
            s => PackageError::NetworkFailed(Some(format!("HTTP {s}").into())),
        })?;
    let mut archive = tar::Archive::new(flate2::read::GzDecoder::new(data.as_slice()));
    let mut files = PackageFiles::new();
    let malformed = |e: std::io::Error| PackageError::MalformedArchive(Some(e.to_string().into()));
    for entry in archive.entries().map_err(malformed)? {
        let mut entry = entry.map_err(malformed)?;
        if !entry.header().entry_type().is_file() {
            continue;
        }
        let path = entry
            .path()
            .map_err(malformed)?
            .to_string_lossy()
            .trim_start_matches("./")
            .to_string();
        let mut buf = Vec::new();
        entry.read_to_end(&mut buf).map_err(malformed)?;
        files.insert(path, Bytes::new(buf));
    }
    Ok(files)
}
