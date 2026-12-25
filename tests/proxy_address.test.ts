import assert from "node:assert/strict";
import { isProxyAddress } from "../src/lib/proxyAddress.ts";

for (const good of ["127.0.0.1:8080", " proxy.example.net:3128 ", "http://10.0.0.1:80", "https://user:pw@p.example:443/", "[::1]:8080"]) {
  assert.equal(isProxyAddress(good), true, good);
}
for (const bad of ["", "127.0.0.1", "host:", "host:0", "host:70000", "socks5://1.2.3.4:1080", "a b:80", ":8080"]) {
  assert.equal(isProxyAddress(bad), false, bad);
}
console.log("proxy address checks passed");
