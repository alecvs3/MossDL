use super::*;

fn compare(cases: &[Value]) -> Vec<String> {
    let mut wrong = Vec::new();
    for (n, case) in cases.iter().enumerate() {
        let s = |k: &str| case[k].as_str().unwrap_or("");
        let numbers = |k: &str| -> Vec<f64> { case[k].as_array().unwrap().iter().map(|v| v.as_f64().unwrap()).collect() };
        let model = MODEL.as_ref().unwrap();
        let (rows, got): (Vec<Vec<f64>>, Vec<f64>) = if s("kind") == "links" {
            let links: Vec<Link> = case["links"].as_array().unwrap().iter()
                .map(|l| Link { url: l[0].as_str().unwrap(), text: l[1].as_str().unwrap() }).collect();
            let rows = link_rows(s("goal"), &links, s("here"), s("start"));
            let start = format!("https://{}", s("start"));
            for (i, (l, w)) in links.iter().zip(numbers("weights")).enumerate() {
                let got = routes::weight(s("goal"), &start, l.url, l.text);
                if (got - w).abs() > 1e-9 { wrong.push(format!("case {n} link {i} weight: {got} not {w} | {}", l.url)); }
            }
            let out = rows.iter().map(|r| 1.0 / (1.0 + (-model.links.score(r)).exp())).collect();
            (rows, out)
        } else {
            let files: Vec<FileSeen> = case["files"].as_array().unwrap().iter().map(|f| FileSeen {
                name: f["name"].as_str().unwrap(), url: f["href"].as_str().unwrap(), text: f["text"].as_str().unwrap(), page: f["page"].as_str().unwrap_or(""), value: f["v"].as_f64().unwrap(),
            }).collect();
            compare_files(model, s("goal"), &files, s("start"), case["unopened"].as_f64().unwrap())
        };
        for (i, (row, want)) in rows.iter().zip(case["rows"].as_array().unwrap()).enumerate() {
            let want = want.as_array().unwrap();
            assert_eq!(row.len(), want.len(), "case {n}");
            for (c, (a, b)) in row.iter().zip(want).enumerate() {
                if (a - b.as_f64().unwrap()).abs() > 1e-6 { wrong.push(format!("case {n} item {i} column {c}: {a} not {b} | {}", case[if s("kind") == "links" { "links" } else { "files" }][i])); }
            }
        }
        for (i, (a, b)) in got.iter().zip(numbers("out")).enumerate() {
            if (a - b).abs() > 1e-4 { wrong.push(format!("case {n} item {i} chance: {a} not {b}")); }
        }
    }
    wrong
}

#[test]
fn matches_the_training_code_on_made_up_cases() {
    let cases: Vec<Value> = serde_json::from_str(include_str!("explore_pick_cases.json")).unwrap();
    let wrong = compare(&cases);
    assert!(wrong.is_empty(), "{} differences\n{}", wrong.len(), wrong[..wrong.len().min(40)].join("\n"));
}

/// Real recorded pages stay out of Git: point EXPLORE_PICK_REAL_CASES at a local export to run this.
#[test]
#[ignore = "needs a local export of recorded pages"]
fn matches_the_training_code_on_recorded_pages() {
    let path = std::env::var("EXPLORE_PICK_REAL_CASES").expect("EXPLORE_PICK_REAL_CASES");
    let cases: Vec<Value> = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
    let wrong = compare(&cases);
    assert!(wrong.is_empty(), "{} differences in {} cases\n{}", wrong.len(), cases.len(), wrong[..wrong.len().min(40)].join("\n"));
}

/// Both steps, the way the app runs them: rate the links, then compare the files.
fn rate(goal: &str, names: &[&str]) -> (Vec<f64>, Value) {
    let url = |n: &str| format!("https://example.org/dl/{n}");
    let links: Vec<Value> = names.iter().map(|n| serde_json::json!({"url": url(n), "text": "Download"})).collect();
    let start = "https://example.org/tool";
    let first = handle_request(&serde_json::json!({"goal": goal, "start": start, "here": start, "links": links})).unwrap();
    let mut files: Vec<(usize, Value)> = names.iter().enumerate()
        .map(|(i, n)| (i, serde_json::json!({"name": n, "url": url(n), "text": "Download", "value": first["links"][i]["chance"]}))).collect();
    files.sort_by(|a, b| b.1["value"].as_f64().unwrap().total_cmp(&a.1["value"].as_f64().unwrap()));
    let out = handle_request(&serde_json::json!({"goal": goal, "start": start, "files": files.iter().map(|f| &f.1).collect::<Vec<_>>()})).unwrap();
    let mut chances = vec![0.0; names.len()];
    for ((i, _), f) in files.iter().zip(out["files"].as_array().unwrap()) { chances[*i] = f["chance"].as_f64().unwrap(); }
    (chances, out)
}

#[test]
fn chances_add_up_and_the_asked_for_file_wins() {
    let systems = ["sampletool-1.2-win64.exe", "sampletool-1.2-macos.dmg", "sampletool-1.2-amd64.deb"];
    let chips = ["sampletool-1.2-x64.dmg", "sampletool-1.2-arm64.dmg"];
    let versions = ["sampletool-1.2-win64.exe", "sampletool-1.3-win64.exe", "sampletool-0.9-win64.exe"];
    let mut wrong = Vec::new();
    for (goal, names, best) in [
        ("Sample Tool for Mac", &systems[..], 1), ("Sample Tool for Windows", &systems[..], 0), ("Sample Tool for Linux", &systems[..], 2),
        ("Sample Tool for Apple Silicon Mac", &chips[..], 1), ("Sample Tool for Intel Mac", &chips[..], 0),
        ("Sample Tool 0.9 for Windows", &versions[..], 2), ("latest Sample Tool for Windows", &versions[..], 1),
    ] {
        let (chances, out) = rate(goal, names);
        assert!((chances.iter().sum::<f64>() + out["none"].as_f64().unwrap() - 1.0).abs() < 1e-9);
        if (0..names.len()).any(|i| i != best && chances[i] >= chances[best]) { wrong.push(format!("{goal}: {names:?} {chances:.2?}")); }
    }
    assert!(wrong.is_empty(), "{}", wrong.join("\n"));
}

#[test]
fn a_product_named_after_a_file_type_is_not_a_request_for_that_type() {
    let names = ["7z2606-x64.exe", "7z2606-arm64.exe", "7za920.zip", "7z2606-linux-x64.tar.xz"];
    for goal in ["7-Zip for 64-bit Windows", "7zip for 64-bit Windows"] {
        let (chances, _) = rate(goal, &names);
        assert!((1..names.len()).all(|i| chances[i] < chances[0]), "{goal}: {chances:.2?}");
    }
}

#[test]
fn a_file_nothing_ties_to_the_product_stays_unlikely() {
    let file = serde_json::json!({"name": "promo.mp4", "url": "https://ads.example.net/promo.mp4", "text": "", "page": "https://ads.example.net/x", "value": 0.9});
    let out = handle_request(&serde_json::json!({"goal": "Sample Tool for Windows", "start": "https://example.org/get", "files": [file]})).unwrap();
    assert!(out["files"][0]["chance"].as_f64().unwrap() <= NO_TIE_LIMIT);
}

#[test]
fn another_version_than_the_one_asked_for_is_never_called_likely() {
    let (chances, _) = rate("Sample Tool 3.1.0 for Windows", &["sampletool-2.4.0-win64.exe"]);
    assert!(chances[0] <= ANOTHER_VERSION_LIMIT, "{chances:?}");
    let (chances, _) = rate("Sample Tool 2.4 for Windows", &["sampletool-2.4.0-win64.exe"]);
    assert!(chances[0] > ANOTHER_VERSION_LIMIT, "{chances:?}");
}

#[test]
fn refuses_a_blank_request_and_bad_numbers() {
    assert!(handle_request(&serde_json::json!({"goal": " ", "start": "https://example.org"})).is_err());
    let bad = serde_json::json!({"goal": "tool", "start": "https://example.org", "files": [{"name": "a.zip", "url": "https://example.org/a.zip", "value": -1.0}]});
    assert!(handle_request(&bad).is_err());
}
