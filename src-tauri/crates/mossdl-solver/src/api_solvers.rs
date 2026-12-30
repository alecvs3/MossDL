//! Typed HTTP request/response builders for third-party CAPTCHA & clearance APIs:
//! 2Captcha, AntiCaptcha, CapSolver, and FlareSolverr.

use std::collections::HashMap;

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ApiTaskRequest {
    pub endpoint: String,
    pub body: Value,
}

/// Execute an `ApiTaskRequest` over HTTP POST using a shared `reqwest::Client`.
pub async fn post_json_request(
    client: &reqwest::Client,
    req: &ApiTaskRequest,
) -> Result<Value, String> {
    let payload = serde_json::to_vec(&req.body)
        .map_err(|e| format!("Failed to serialize API solver request: {e}"))?;
    let resp = client
        .post(&req.endpoint)
        .header(reqwest::header::CONTENT_TYPE, "application/json")
        .body(payload)
        .send()
        .await
        .map_err(|e| format!("API solver POST {} failed: {e}", req.endpoint))?;
    let status = resp.status();
    let text = resp
        .text()
        .await
        .map_err(|e| format!("Failed to read API solver response: {e}"))?;
    if !status.is_success() {
        return Err(format!("API solver HTTP {}: {}", status.as_u16(), text));
    }
    serde_json::from_str::<Value>(&text)
        .map_err(|e| format!("Invalid JSON from API solver ({}): {e}", req.endpoint))
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub enum ApiPollResult {
    Processing,
    Ready(Value),
    Error(String),
}

// ============================================================================
// 2Captcha (v2 createTask / getTaskResult)
// ============================================================================

#[derive(Debug, Clone)]
pub struct TwoCaptchaClient {
    pub api_key: String,
    pub base_url: String,
}

impl TwoCaptchaClient {
    pub fn new(api_key: impl Into<String>) -> Self {
        Self {
            api_key: api_key.into(),
            base_url: "https://api.2captcha.com".to_owned(),
        }
    }

    pub fn build_image_task(&self, base64_body: &str) -> ApiTaskRequest {
        ApiTaskRequest {
            endpoint: format!("{}/createTask", self.base_url),
            body: json!({
                "clientKey": self.api_key,
                "task": {
                    "type": "ImageToTextTask",
                    "body": base64_body,
                }
            }),
        }
    }

    pub fn build_turnstile_task(&self, website_url: &str, site_key: &str) -> ApiTaskRequest {
        ApiTaskRequest {
            endpoint: format!("{}/createTask", self.base_url),
            body: json!({
                "clientKey": self.api_key,
                "task": {
                    "type": "TurnstileTaskProxyless",
                    "websiteURL": website_url,
                    "websiteKey": site_key,
                }
            }),
        }
    }

    pub fn build_recaptcha_v2_task(&self, website_url: &str, site_key: &str) -> ApiTaskRequest {
        ApiTaskRequest {
            endpoint: format!("{}/createTask", self.base_url),
            body: json!({
                "clientKey": self.api_key,
                "task": {
                    "type": "RecaptchaV2TaskProxyless",
                    "websiteURL": website_url,
                    "websiteKey": site_key,
                }
            }),
        }
    }

    pub fn build_get_result(&self, task_id: &str) -> ApiTaskRequest {
        ApiTaskRequest {
            endpoint: format!("{}/getTaskResult", self.base_url),
            body: json!({
                "clientKey": self.api_key,
                "taskId": task_id,
            }),
        }
    }

    pub fn parse_create_response(resp: &Value) -> Result<String, String> {
        parse_standard_create_task(resp, "2Captcha")
    }

    pub fn parse_poll_response(resp: &Value) -> ApiPollResult {
        parse_standard_poll_result(resp, "2Captcha")
    }
}

// ============================================================================
// AntiCaptcha
// ============================================================================

#[derive(Debug, Clone)]
pub struct AntiCaptchaClient {
    pub api_key: String,
    pub base_url: String,
}

impl AntiCaptchaClient {
    pub fn new(api_key: impl Into<String>) -> Self {
        Self {
            api_key: api_key.into(),
            base_url: "https://api.anti-captcha.com".to_owned(),
        }
    }

    pub fn build_turnstile_task(&self, website_url: &str, site_key: &str) -> ApiTaskRequest {
        ApiTaskRequest {
            endpoint: format!("{}/createTask", self.base_url),
            body: json!({
                "clientKey": self.api_key,
                "task": {
                    "type": "TurnstileTaskProxyless",
                    "websiteURL": website_url,
                    "websiteKey": site_key,
                }
            }),
        }
    }

    pub fn build_hcaptcha_task(&self, website_url: &str, site_key: &str) -> ApiTaskRequest {
        ApiTaskRequest {
            endpoint: format!("{}/createTask", self.base_url),
            body: json!({
                "clientKey": self.api_key,
                "task": {
                    "type": "HCaptchaTaskProxyless",
                    "websiteURL": website_url,
                    "websiteKey": site_key,
                }
            }),
        }
    }

    pub fn build_get_result(&self, task_id: i64) -> ApiTaskRequest {
        ApiTaskRequest {
            endpoint: format!("{}/getTaskResult", self.base_url),
            body: json!({
                "clientKey": self.api_key,
                "taskId": task_id,
            }),
        }
    }

    pub fn parse_create_response(resp: &Value) -> Result<String, String> {
        parse_standard_create_task(resp, "AntiCaptcha")
    }

    pub fn parse_poll_response(resp: &Value) -> ApiPollResult {
        parse_standard_poll_result(resp, "AntiCaptcha")
    }
}

// ============================================================================
// CapSolver
// ============================================================================

#[derive(Debug, Clone)]
pub struct CapSolverClient {
    pub api_key: String,
    pub base_url: String,
}

impl CapSolverClient {
    pub fn new(api_key: impl Into<String>) -> Self {
        Self {
            api_key: api_key.into(),
            base_url: "https://api.capsolver.com".to_owned(),
        }
    }

    pub fn build_turnstile_task(&self, website_url: &str, site_key: &str) -> ApiTaskRequest {
        ApiTaskRequest {
            endpoint: format!("{}/createTask", self.base_url),
            body: json!({
                "clientKey": self.api_key,
                "task": {
                    "type": "AntiTurnstileTaskProxyLess",
                    "websiteURL": website_url,
                    "websiteKey": site_key,
                }
            }),
        }
    }

    pub fn build_recaptcha_v2_task(&self, website_url: &str, site_key: &str) -> ApiTaskRequest {
        ApiTaskRequest {
            endpoint: format!("{}/createTask", self.base_url),
            body: json!({
                "clientKey": self.api_key,
                "task": {
                    "type": "ReCaptchaV2TaskProxyLess",
                    "websiteURL": website_url,
                    "websiteKey": site_key,
                }
            }),
        }
    }

    pub fn build_get_result(&self, task_id: &str) -> ApiTaskRequest {
        ApiTaskRequest {
            endpoint: format!("{}/getTaskResult", self.base_url),
            body: json!({
                "clientKey": self.api_key,
                "taskId": task_id,
            }),
        }
    }

    pub fn parse_create_response(resp: &Value) -> Result<String, String> {
        parse_standard_create_task(resp, "CapSolver")
    }

    pub fn parse_poll_response(resp: &Value) -> ApiPollResult {
        parse_standard_poll_result(resp, "CapSolver")
    }
}

// ============================================================================
// FlareSolverr
// ============================================================================

#[derive(Debug, Clone)]
pub struct FlareSolverrClient {
    pub endpoint: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct FlareSolverrSolution {
    pub url: String,
    pub status: u16,
    pub user_agent: String,
    pub response_html: String,
    pub cookies: HashMap<String, String>,
}

impl FlareSolverrClient {
    pub fn new(endpoint: impl Into<String>) -> Self {
        Self {
            endpoint: endpoint.into(),
        }
    }

    pub fn build_get_request(
        &self,
        url: &str,
        max_timeout_ms: u64,
        session: Option<&str>,
        proxy_url: Option<&str>,
    ) -> ApiTaskRequest {
        let mut body = json!({
            "cmd": "request.get",
            "url": url,
            "maxTimeout": max_timeout_ms,
        });
        if let Some(s) = session {
            body["session"] = Value::String(s.to_owned());
        }
        if let Some(p) = proxy_url {
            body["proxy"] = json!({ "url": p });
        }
        ApiTaskRequest {
            endpoint: self.endpoint.clone(),
            body,
        }
    }

    pub fn parse_response(resp: &Value) -> Result<FlareSolverrSolution, String> {
        let status_str = resp.get("status").and_then(|v| v.as_str()).unwrap_or("");
        if status_str != "ok" {
            let msg = resp
                .get("message")
                .and_then(|v| v.as_str())
                .unwrap_or("unknown FlareSolverr error");
            return Err(format!("FlareSolverr failed: {msg}"));
        }
        let sol = resp
            .get("solution")
            .ok_or_else(|| "FlareSolverr response missing solution object".to_owned())?;
        let mut cookies = HashMap::new();
        if let Some(arr) = sol.get("cookies").and_then(|v| v.as_array()) {
            for c in arr {
                if let (Some(k), Some(v)) = (
                    c.get("name").and_then(|x| x.as_str()),
                    c.get("value").and_then(|x| x.as_str()),
                ) {
                    cookies.insert(k.to_owned(), v.to_owned());
                }
            }
        }
        Ok(FlareSolverrSolution {
            url: sol.get("url").and_then(|v| v.as_str()).unwrap_or("").to_owned(),
            status: sol.get("status").and_then(|v| v.as_u64()).unwrap_or(200) as u16,
            user_agent: sol.get("userAgent").and_then(|v| v.as_str()).unwrap_or("").to_owned(),
            response_html: sol.get("response").and_then(|v| v.as_str()).unwrap_or("").to_owned(),
            cookies,
        })
    }
}

fn parse_standard_create_task(resp: &Value, provider: &str) -> Result<String, String> {
    let err_id = resp.get("errorId").and_then(|v| v.as_i64()).unwrap_or(0);
    if err_id != 0 {
        let desc = resp
            .get("errorDescription")
            .or_else(|| resp.get("errorCode"))
            .and_then(|v| v.as_str())
            .unwrap_or("unknown error");
        return Err(format!("{provider} createTask error ({err_id}): {desc}"));
    }
    match resp.get("taskId") {
        Some(Value::String(s)) if !s.is_empty() => Ok(s.clone()),
        Some(Value::Number(n)) => Ok(n.to_string()),
        _ => Err(format!("{provider} createTask missing taskId")),
    }
}

fn parse_standard_poll_result(resp: &Value, provider: &str) -> ApiPollResult {
    let err_id = resp.get("errorId").and_then(|v| v.as_i64()).unwrap_or(0);
    if err_id != 0 {
        let desc = resp
            .get("errorDescription")
            .or_else(|| resp.get("errorCode"))
            .and_then(|v| v.as_str())
            .unwrap_or("unknown error");
        return ApiPollResult::Error(format!("{provider} poll error ({err_id}): {desc}"));
    }
    match resp.get("status").and_then(|v| v.as_str()) {
        Some("ready") => ApiPollResult::Ready(resp.get("solution").cloned().unwrap_or(Value::Null)),
        Some("processing") | Some("idle") => ApiPollResult::Processing,
        other => ApiPollResult::Error(format!("{provider} unexpected status: {other:?}")),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn twocaptcha_anticaptcha_capsolver_payloads_and_parsing() {
        let tc = TwoCaptchaClient::new("key-2c");
        let req = tc.build_turnstile_task("https://site.test", "0x4AAA");
        assert_eq!(req.endpoint, "https://api.2captcha.com/createTask");
        assert_eq!(req.body["task"]["type"], "TurnstileTaskProxyless");
        assert_eq!(
            TwoCaptchaClient::parse_create_response(&json!({"errorId": 0, "taskId": 98765})).unwrap(),
            "98765"
        );
        assert_eq!(
            TwoCaptchaClient::parse_poll_response(&json!({"errorId": 0, "status": "processing"})),
            ApiPollResult::Processing
        );
        assert_eq!(
            TwoCaptchaClient::parse_poll_response(&json!({
                "errorId": 0,
                "status": "ready",
                "solution": { "token": "cf-tok" }
            })),
            ApiPollResult::Ready(json!({ "token": "cf-tok" }))
        );

        let ac = AntiCaptchaClient::new("key-ac");
        let ac_req = ac.build_hcaptcha_task("https://site.test", "hc-key");
        assert_eq!(ac_req.body["task"]["type"], "HCaptchaTaskProxyless");
        assert!(AntiCaptchaClient::parse_create_response(&json!({
            "errorId": 1,
            "errorDescription": "ERROR_KEY_DOES_NOT_EXIST"
        }))
        .is_err());

        let cs = CapSolverClient::new("key-cs");
        let cs_req = cs.build_turnstile_task("https://site.test", "0x4BBB");
        assert_eq!(cs_req.body["task"]["type"], "AntiTurnstileTaskProxyLess");
        assert_eq!(
            CapSolverClient::parse_create_response(&json!({"errorId": 0, "taskId": "uuid-abc"})).unwrap(),
            "uuid-abc"
        );
    }

    #[test]
    fn flaresolverr_request_and_response_parsing() {
        let fs = FlareSolverrClient::new("http://127.0.0.1:8191/v1");
        let req = fs.build_get_request(
            "https://protected.example/dl",
            45_000,
            Some("sess-1"),
            Some("http://127.0.0.1:8080"),
        );
        assert_eq!(req.body["cmd"], "request.get");
        assert_eq!(req.body["maxTimeout"], 45_000);
        assert_eq!(req.body["session"], "sess-1");
        assert_eq!(req.body["proxy"]["url"], "http://127.0.0.1:8080");

        let parsed = FlareSolverrClient::parse_response(&json!({
            "status": "ok",
            "solution": {
                "url": "https://protected.example/dl",
                "status": 200,
                "userAgent": "Mozilla/5.0 Chrome/149.0",
                "response": "<html>ok</html>",
                "cookies": [
                    { "name": "cf_clearance", "value": "abc123" }
                ]
            }
        }))
        .unwrap();
        assert_eq!(parsed.status, 200);
        assert_eq!(parsed.cookies.get("cf_clearance").map(String::as_str), Some("abc123"));
        assert_eq!(parsed.response_html, "<html>ok</html>");
    }
}
