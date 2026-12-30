//! The files of a cloud folder as a tree with ticks. Same rules as `src/treePicker.ts`.

use std::collections::{HashMap, HashSet, VecDeque};

use serde_json::Value;

use crate::explore_checks::Check;

const OPEN_CHILDREN: usize = 5;
const OPEN_ROWS: usize = 120;
const OPEN_DEPTH: usize = 8;

#[derive(Clone, Debug, Default)]
pub struct Item {
    pub id: String,
    pub name: String,
    pub folder: bool,
    pub size: Option<u64>,
    pub duration: Option<f64>,
    pub track: Option<i64>,
    pub badge: Option<String>,
    /// Paid or protected; it cannot be downloaded.
    pub locked: bool,
    /// Why the site cannot hand this entry out, such as a Google form.
    pub refused: Option<String>,
    /// Indexes into `Tree::items`.
    pub children: Vec<usize>,
}

#[derive(Clone, Debug, Default)]
pub struct Tree {
    pub items: Vec<Item>,
    pub roots: Vec<usize>,
    pub open: HashSet<usize>,
    pub ticked: HashSet<usize>,
}

impl Tree {
    /// Everything is ticked at first, and the first folders are open.
    pub fn from_items(list: &[Value]) -> Self {
        let mut keys: HashMap<String, usize> = HashMap::new();
        let mut items = Vec::new();
        let mut parents = Vec::new();
        for (n, value) in list.iter().filter(|v| v["display_name"].is_string()).enumerate() {
            let text = |v: &Value| v.as_str().map(str::to_string).or(v.as_i64().map(|n| n.to_string())).filter(|t| !t.is_empty());
            let id = text(&value["item_id"]).unwrap_or_else(|| format!("item-{n}"));
            keys.insert(id.clone(), n);
            if let Some(node) = text(&value["metadata"]["node"]) {
                keys.insert(node, n);
            }
            parents.push(text(&value["metadata"]["parent_id"]));
            let locked = value["drm_protected"] == true;
            items.push(Item {
                id,
                name: value["display_name"].as_str().unwrap_or_default().to_string(),
                folder: value["metadata"]["type"] == "folder",
                size: value["size"].as_u64(),
                duration: value["duration"].as_f64().filter(|s| *s > 0.0),
                track: value["track_number"].as_i64(),
                badge: text(&value["quality_badge"]).or(locked.then(|| "DRM".into())),
                locked,
                refused: (value["metadata"]["type"] == "unsupported")
                    .then(|| text(&value["metadata"]["unsupported_reason"]).unwrap_or_else(|| crate::i18n::t("native.cantDownload").into())),
                children: Vec::new(),
            });
        }
        let mut roots = Vec::new();
        for (n, parent) in parents.iter().enumerate() {
            match parent.as_ref().and_then(|key| keys.get(key)).filter(|p| **p != n && items[**p].folder) {
                Some(&parent) => items[parent].children.push(n),
                None => roots.push(n),
            }
        }
        let order: Vec<_> = items.iter().map(|i| (!i.folder, i.track.unwrap_or(i64::MAX), i.name.to_lowercase())).collect();
        items.iter_mut().for_each(|i| i.children.sort_by(|a, b| order[*a].cmp(&order[*b])));
        roots.sort_by(|a, b| order[*a].cmp(&order[*b]));
        let mut tree = Self { items, roots, ..Self::default() };
        tree.ticked = tree.all_files().into_iter().collect();
        tree.open_first_folders();
        tree
    }

    fn open_first_folders(&mut self) {
        let mut rows = self.roots.len();
        let mut queue = VecDeque::new();
        for &root in self.roots.iter().filter(|r| self.items[**r].folder) {
            self.open.insert(root);
            rows += self.items[root].children.len();
            queue.extend(self.items[root].children.iter().map(|child| (*child, 1)));
        }
        while let Some((n, depth)) = queue.pop_front() {
            let item = &self.items[n];
            let count = item.children.len();
            if item.folder && depth < OPEN_DEPTH && count <= OPEN_CHILDREN && rows + count <= OPEN_ROWS {
                self.open.insert(n);
                rows += count;
                queue.extend(item.children.iter().map(|child| (*child, depth + 1)));
            }
        }
    }

    /// The files at or below `n` that can be downloaded.
    pub fn files(&self, n: usize) -> Vec<usize> {
        let mut found = Vec::new();
        let mut stack = vec![n];
        while let Some(at) = stack.pop() {
            let item = &self.items[at];
            if item.folder {
                stack.extend(item.children.iter().rev());
            } else if !item.locked && item.refused.is_none() {
                found.push(at);
            }
        }
        found
    }

    pub fn all_files(&self) -> Vec<usize> {
        self.roots.iter().flat_map(|root| self.files(*root)).collect()
    }

    pub fn check(&self, files: &[usize]) -> Check {
        match files.iter().filter(|n| self.ticked.contains(n)).count() {
            0 => Check::Off,
            count if count == files.len() => Check::On,
            _ => Check::Mixed,
        }
    }

    /// Tick all of them, or none when all were ticked.
    pub fn toggle(&mut self, files: &[usize]) {
        let on = self.check(files) != Check::On;
        for n in files {
            if on { self.ticked.insert(*n) } else { self.ticked.remove(n) };
        }
    }

    pub fn toggle_open(&mut self, n: usize) {
        if !self.open.remove(&n) {
            self.open.insert(n);
        }
    }

    /// Visible rows with their depth.
    pub fn rows(&self) -> Vec<(usize, usize)> {
        let mut rows = Vec::new();
        let mut stack: Vec<(usize, usize)> = self.roots.iter().rev().map(|n| (*n, 0)).collect();
        while let Some((n, depth)) = stack.pop() {
            rows.push((n, depth));
            if self.open.contains(&n) {
                stack.extend(self.items[n].children.iter().rev().map(|child| (*child, depth + 1)));
            }
        }
        rows
    }

    pub fn ticked_ids(&self) -> Vec<String> {
        self.all_files().into_iter().filter(|n| self.ticked.contains(n)).map(|n| self.items[n].id.clone()).collect()
    }

    pub fn ticked_size(&self) -> u64 {
        self.ticked.iter().filter_map(|n| self.items[*n].size).sum()
    }
}

#[cfg(test)]
mod tests {
    use super::Tree;
    use crate::explore_checks::Check;
    use serde_json::json;

    fn tree() -> Tree {
        Tree::from_items(&[
            json!({ "item_id": "f", "display_name": "Season", "metadata": { "type": "folder", "node": "n1" } }),
            json!({ "item_id": "b", "display_name": "b.mkv", "size": 20, "metadata": { "parent_id": "n1" } }),
            json!({ "item_id": "a", "display_name": "a.mkv", "size": 10, "metadata": { "parent_id": "n1" } }),
            json!({ "item_id": "x", "display_name": "paid.mp3", "drm_protected": true, "metadata": { "parent_id": "n1" } }),
            json!({ "item_id": "r", "display_name": "readme.txt", "metadata": {} }),
            json!({ "display_name": 5 }),
        ])
    }

    #[test]
    fn folders_come_first_and_everything_is_ticked() {
        let tree = tree();
        let shown: Vec<_> = tree.rows().iter().map(|(n, depth)| (tree.items[*n].name.as_str(), *depth)).collect();
        assert_eq!(shown, [("Season", 0), ("a.mkv", 1), ("b.mkv", 1), ("paid.mp3", 1), ("readme.txt", 0)]);
        assert_eq!(tree.ticked_ids(), ["a", "b", "r"], "a protected file is never sent");
        assert_eq!(tree.ticked_size(), 30);
    }

    #[test]
    fn a_folder_ticks_what_is_in_it() {
        let mut tree = tree();
        let season = tree.files(tree.roots[0]);
        tree.toggle(&season[..1]);
        assert_eq!(tree.check(&season), Check::Mixed);
        tree.toggle(&season);
        assert_eq!(tree.check(&season), Check::On);
        tree.toggle(&season);
        assert_eq!(tree.ticked_ids(), ["r"]);
    }

    #[test]
    fn what_the_site_cannot_hand_out_is_shown_but_never_sent() {
        let tree = Tree::from_items(&[
            json!({ "item_id": "a", "display_name": "a.zip", "metadata": { "type": "file" } }),
            json!({ "item_id": "q", "display_name": "Survey", "metadata": { "type": "unsupported", "unsupported_reason": "Google form items cannot be downloaded" } }),
        ]);
        assert_eq!((tree.rows().len(), tree.ticked_ids()), (2, vec!["a".to_string()]));
        assert_eq!(tree.items[1].refused.as_deref(), Some("Google form items cannot be downloaded"));
        assert!(tree.items[0].refused.is_none() && !tree.items[1].locked);
    }

    #[test]
    fn an_item_that_names_itself_as_parent_stays_visible() {
        let tree = Tree::from_items(&[json!({ "item_id": "f", "display_name": "Loop", "metadata": { "type": "folder", "parent_id": "f" } })]);
        assert_eq!(tree.rows().len(), 1);
    }
}
