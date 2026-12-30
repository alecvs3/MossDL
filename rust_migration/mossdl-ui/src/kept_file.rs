//! Small things the window remembers in a file of its own, such as the height of the log panel.

use std::io::ErrorKind;
use std::path::PathBuf;

use serde_json::Value;

#[derive(Clone, Debug, PartialEq)]
pub struct KeptFile(PathBuf);

impl KeptFile {
    pub fn new(folder: PathBuf, name: &str) -> Self {
        Self(folder.join(name))
    }

    /// `None` before the first save. An unreadable file counts as none, and is said.
    pub fn read(&self) -> Option<Value> {
        let read = match std::fs::read(&self.0) {
            Ok(bytes) => serde_json::from_slice(&bytes).map_err(|e| e.to_string()),
            Err(error) if error.kind() == ErrorKind::NotFound => return None,
            Err(error) => Err(error.to_string()),
        };
        read.map_err(|error| eprintln!("[mossdl-ui] {} not read: {error}", self.0.display())).ok()
    }

    pub fn write(&self, value: &Value) {
        if let Err(error) = std::fs::write(&self.0, value.to_string()) {
            eprintln!("[mossdl-ui] {} not saved: {error}", self.0.display());
        }
    }
}

#[cfg(test)]
mod tests {
    use super::KeptFile;
    use serde_json::json;

    #[test]
    fn a_value_comes_back_and_a_broken_file_does_not() {
        let folder = std::env::temp_dir().join(format!("mossdl-kept-{}", std::process::id()));
        std::fs::create_dir_all(&folder).unwrap();
        let file = KeptFile::new(folder.clone(), "a.json");
        assert_eq!(file.read(), None);
        file.write(&json!({ "height": 200 }));
        assert_eq!(file.read(), Some(json!({ "height": 200 })));
        std::fs::write(folder.join("a.json"), "{").unwrap();
        assert_eq!(file.read(), None);
        std::fs::remove_dir_all(folder).unwrap();
    }
}
