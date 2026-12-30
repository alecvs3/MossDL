//! Presses a Turnstile checkbox once it is there. The box sits in a closed shadow root inside a frame of its own
//! process, so it is located there and pressed through the page. Before the box appears there is nothing to press:
//! a click into a check that still runs only makes it more suspicious.

use serde_json::{json, Value};

use crate::guard::Shared;
use crate::page::StealthPage;
use crate::turnstile::{dispatch_human_click, get_pierced_document, quad_bounding_box, BoundingBox};

const CHECK_HOST: &str = "challenges.cloudflare.com";

#[derive(Debug, PartialEq)]
pub(crate) enum Check {
    /// No frame of a check on the page.
    None,
    /// The check runs by itself, or already has its answer.
    Working,
    Pressed,
}

fn attribute<'a>(node: &'a Value, name: &str) -> Option<&'a str> {
    let attributes = node["attributes"].as_array()?;
    attributes.chunks(2).find(|pair| pair[0].as_str() == Some(name)).and_then(|pair| pair.get(1)?.as_str())
}

/// The first node that `wanted` accepts, through shadow roots and frames of the same process.
pub(crate) fn find_node<'a>(node: &'a Value, wanted: &dyn Fn(&Value) -> bool) -> Option<&'a Value> {
    if wanted(node) {
        return Some(node);
    }
    let children = ["shadowRoots", "children"].into_iter().filter_map(|k| node[k].as_array()).flatten();
    children.chain(node.get("contentDocument")).find_map(|child| find_node(child, wanted))
}

pub(crate) fn is_check_frame(node: &Value) -> bool {
    node["nodeName"].as_str().is_some_and(|n| n.eq_ignore_ascii_case("iframe")) && attribute(node, "src").is_some_and(|src| src.contains(CHECK_HOST))
}

pub(crate) fn is_checkbox(node: &Value) -> bool {
    node["nodeName"].as_str().is_some_and(|n| n.eq_ignore_ascii_case("input")) && attribute(node, "type") == Some("checkbox")
}

async fn box_of(shared: &Shared, session: &str, node: &Value) -> Option<BoundingBox> {
    let answer = shared.transport.send("DOM.getContentQuads", json!({ "backendNodeId": node["backendNodeId"] }), Some(session)).await.ok()?;
    let quad: Vec<f64> = answer["quads"].get(0)?.as_array()?.iter().filter_map(Value::as_f64).collect();
    quad_bounding_box(&quad)
}

/// `patient`: the check has been there for a while without showing a box we can read, so press where the box always is.
pub(crate) async fn press_check(page: &StealthPage, shared: &Shared, patient: bool) -> Result<Check, String> {
    let session = page.session_id();
    let root = get_pierced_document(&shared.transport, session).await?;
    let Some(frame) = find_node(&root, &is_check_frame) else { return Ok(Check::None) };
    shared.transport.post("DOM.scrollIntoViewIfNeeded", json!({ "backendNodeId": frame["backendNodeId"] }), Some(session));
    let Some(outer) = box_of(shared, session, frame).await else { return Ok(Check::Working) };
    if outer.width < 20.0 || outer.height < 20.0 {
        return Ok(Check::Working); // an invisible check answers by itself
    }
    let child = shared.seen().challenge_sessions.get(frame["frameId"].as_str().unwrap_or_default()).cloned();
    let target = if let Some(child) = &child {
        let inner = get_pierced_document(&shared.transport, child).await?;
        match find_node(&inner, &is_checkbox) {
            // Positions inside the frame count from the frame's corner.
            Some(node) => box_of(shared, child, node).await.map(|b| BoundingBox { x: outer.x + b.x, y: outer.y + b.y, ..b }),
            None => None,
        }
    } else {
        match frame.get("contentDocument").and_then(|d| find_node(d, &is_checkbox)) {
            Some(node) => box_of(shared, session, node).await,
            None => None,
        }
    };
    let target = match target {
        Some(found) => found,
        None if patient => BoundingBox { x: outer.x + 18.0, y: outer.y + outer.height / 2.0 - 10.0, width: 20.0, height: 20.0 },
        None => return Ok(Check::Working),
    };
    let (x, y) = crate::turnstile::jittered_point_in_box(target, crate::turnstile::default_time_seed());
    dispatch_human_click(&shared.transport, session, x, y, None).await?;
    Ok(Check::Pressed)
}
