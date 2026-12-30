//! Evaluates the picker's trained trees. Numbers are compared as f32, the way they were trained.

use serde::Deserialize;

/// `(column, threshold, left, right)`; column -1 marks a leaf whose value is `threshold`.
#[derive(Debug, Clone, Copy, Deserialize)]
struct Node(i32, f32, u16, u16);

#[derive(Debug, Deserialize)]
pub struct Forest {
    pub columns: usize,
    base: f64,
    trees: Vec<Vec<Node>>,
}

impl Forest {
    pub fn check(&self) -> Result<(), String> {
        for (t, tree) in self.trees.iter().enumerate() {
            for (i, Node(column, _, left, right)) in tree.iter().enumerate() {
                let forward = |n: u16| usize::from(n) > i && usize::from(n) < tree.len();
                if *column >= 0 && (*column as usize >= self.columns || !forward(*left) || !forward(*right)) {
                    return Err(format!("explore_pick tree {t} node {i} is malformed"));
                }
            }
            if tree.is_empty() {
                return Err(format!("explore_pick tree {t} is empty"));
            }
        }
        Ok(())
    }

    pub fn score(&self, row: &[f64]) -> f64 {
        self.base + self.trees.iter().map(|tree| {
            let mut at = 0;
            loop {
                let Node(column, value, left, right) = tree[at];
                if column < 0 { return f64::from(value); }
                at = usize::from(if (row[column as usize] as f32) < value { left } else { right });
            }
        }).sum::<f64>()
    }
}
