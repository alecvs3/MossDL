use super::*;

#[test]
fn a_sign_in_is_added_for_one_request() {
    assert_eq!(with_sign_in("http://h.test:80", Some("a b:p@:x")), "http://a%20b:p%40%3Ax@h.test:80".replace(":80", ""));
    assert_eq!(with_sign_in("socks5://h.test:1080", Some("a:b")), "socks5://a:b@h.test:1080");
    assert_eq!(with_sign_in("h.test:1080", Some("no colon")), "h.test:1080");
    assert_eq!(with_sign_in("h.test:1080", None), "h.test:1080");
}

#[test]
fn socks_proxies_find_the_names_themselves() {
    let proxy = |kind, endpoint| through(kind, endpoint).map(|way| way.proxy.unwrap());
    assert_eq!(proxy("socks5", "socks5://h:1").unwrap(), "socks5h://h:1");
    assert_eq!(proxy("docker_socks5", "h:1").unwrap(), "socks5h://h:1");
    assert_eq!(proxy("http_proxy", "h:1").unwrap(), "http://h:1");
    assert!(proxy("http_proxy", "").is_err() && proxy("system_vpn", "h:1").is_err());
}
