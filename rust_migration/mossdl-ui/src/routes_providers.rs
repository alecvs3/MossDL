//! The VPN providers MossDL knows: names, setup guides and how each one signs in.
//! Same catalogue as `src/figma/pages/routes/routeTypes.ts` and `providers.ts`.

use crate::i18n::{fill, t};

/// How a provider's locations are reached.
#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Mode {
    Any,
    Single,
    Adapter,
    Exit,
    Tor,
}

impl Mode {
    pub fn text(self) -> &'static str {
        match self {
            Mode::Any => t("native.modeAny"),
            Mode::Single => t("native.modeSingle"),
            Mode::Adapter => t("native.modeAdapter"),
            Mode::Exit => t("native.modeExit"),
            Mode::Tor => t("native.modeTor"),
        }
    }

    pub fn wireguard(self) -> bool {
        matches!(self, Mode::Any | Mode::Single)
    }
}

/// What a provider asks for when you sign in.
#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Auth {
    AccountNumber,
    AccountId,
    AccessToken,
    Credentials,
    OneClick,
    ConfSeed,
}

pub struct Provider {
    pub id: &'static str,
    pub name: &'static str,
    pub badge: &'static str,
    pub color: u32,
    pub mode: Mode,
    pub auth: Option<Auth>,
    /// Label and address. `badge`, the labels, `steps` and `note` hold text keys.
    pub links: &'static [(&'static str, &'static str)],
    pub steps: &'static [&'static str],
    pub note: &'static str,
}

impl Provider {
    pub fn badge_text(&self) -> &str {
        worded(self.badge)
    }

    /// Steps and the note name buttons of this window, so those are filled in as they read.
    pub fn say(&self, key: &'static str) -> String {
        let whole = |key: &'static str| fill(key, &[("providerName", self.name)]);
        fill(
            key,
            &[
                ("name", self.name),
                ("enableFree", &whole("routesExt.enableFreeProvider")),
                ("unlock", &whole("routesExt.unlockAllServers")),
                ("refresh", t("routesExt.refreshExitNodes")),
                ("useExit", t("routesExt.useExitNode")),
                ("detect", t("routesExt.detectLocalTor")),
                ("next", t("routesExt.nextBest")),
            ],
        )
    }

    pub fn link_label(&self, label: &'static str) -> String {
        match label {
            "routesExt.providerSetupPage" => fill(label, &[("name", self.name)]),
            _ => worded(label).to_string(),
        }
    }
}

/// A key's text; product names and titles stay as written.
fn worded(text: &'static str) -> &'static str {
    if text.starts_with("native.") { t(text) } else { text }
}

pub fn provider(id: &str) -> Option<&'static Provider> {
    PROVIDERS.iter().find(|p| p.id == id)
}

pub const PROVIDERS: &[Provider] = &[
    Provider {
        id: "mullvad",
        name: "Mullvad VPN",
        badge: "native.pvBadgeWg",
        color: 0xeab308,
        mode: Mode::Any,
        auth: Some(Auth::AccountNumber),
        links: &[
            ("routesExt.providerSetupPage", "https://mullvad.net/en/account"),
            ("native.pvGluetun", "https://mullvad.net/en/pricing"),
        ],
        steps: &["native.pvMullvad1", "native.pvMullvad2", "native.pvMullvad3"],
        note: "native.pvMullvadNote",
    },
    Provider {
        id: "warp",
        name: "Cloudflare WARP",
        badge: "native.pvBadgeFreeWg",
        color: 0xf59e0b,
        mode: Mode::Single,
        auth: Some(Auth::OneClick),
        links: &[
            ("routesExt.providerSetupPage", "https://1.1.1.1/"),
            ("Cloudflare WARP Docs", "https://developers.cloudflare.com/warp-client/"),
        ],
        steps: &["native.pvWarp1", "native.pvWarp2", "native.pvWarp3"],
        note: "native.pvWarpNote",
    },
    Provider {
        id: "ivpn",
        name: "IVPN",
        badge: "native.pvBadgeWg",
        color: 0x3b82f6,
        mode: Mode::Any,
        auth: Some(Auth::AccountId),
        links: &[
            ("routesExt.providerSetupPage", "https://www.ivpn.net/account"),
            ("native.pvGluetun", "https://www.ivpn.net/pricing/"),
        ],
        steps: &["native.pvIvpn1", "native.pvIvpn2", "native.pvIvpn3"],
        note: "native.pvIvpnNote",
    },
    Provider {
        id: "nordvpn",
        name: "NordVPN (NordLynx)",
        badge: "native.pvBadgeWg",
        color: 0x06b6d4,
        mode: Mode::Any,
        auth: Some(Auth::AccessToken),
        links: &[
            ("routesExt.providerSetupPage", "https://my.nordaccount.com/dashboard/nordvpn/manual-configuration/"),
            ("native.pvGluetun", "https://my.nordaccount.com/"),
        ],
        steps: &["native.pvNord1", "native.pvNord2", "native.pvNord3"],
        note: "native.pvNordNote",
    },
    Provider {
        id: "pia",
        name: "Private Internet Access",
        badge: "native.pvBadgeWg",
        color: 0x22c55e,
        mode: Mode::Any,
        auth: Some(Auth::Credentials),
        links: &[
            ("routesExt.providerSetupPage", "https://www.privateinternetaccess.com/pages/client-sign-in"),
            ("native.pvGluetun", "https://github.com/pia-foss/manual-connections"),
        ],
        steps: &["native.pvPia1", "native.pvPia2", "native.pvPia3"],
        note: "native.pvPiaNote",
    },
    Provider {
        id: "cyberghost",
        name: "CyberGhost",
        badge: "native.pvBadgeWg",
        color: 0xffc107,
        mode: Mode::Any,
        auth: Some(Auth::Credentials),
        links: &[
            ("routesExt.providerSetupPage", "https://my.cyberghostvpn.com/"),
            ("native.pvGluetun", "https://www.cyberghostvpn.com/en_US/account"),
        ],
        steps: &["native.pvEnterLogin", "native.pvCyber2", "native.pvCyber3"],
        note: "native.pvCyberNote",
    },
    Provider {
        id: "ipvanish",
        name: "IPVanish",
        badge: "native.pvBadgeWg",
        color: 0x4caf50,
        mode: Mode::Any,
        auth: Some(Auth::Credentials),
        links: &[
            ("routesExt.providerSetupPage", "https://my.ipvanish.com/"),
            ("native.pvGluetun", "https://my.ipvanish.com/wireguard/"),
        ],
        steps: &["native.pvIpv1", "native.pvIpv2", "native.pvIpv3"],
        note: "native.pvIpvNote",
    },
    Provider {
        id: "ovpn",
        name: "OVPN",
        badge: "native.pvBadgeWg",
        color: 0x6366f1,
        mode: Mode::Any,
        auth: Some(Auth::Credentials),
        links: &[
            ("routesExt.providerSetupPage", "https://www.ovpn.com/en/account"),
            ("native.pvGluetun", "https://www.ovpn.com/en/wireguard"),
        ],
        steps: &["native.pvOvpn1", "native.pvOvpn2", "native.pvOvpn3"],
        note: "native.pvOvpnNote",
    },
    Provider {
        id: "expressvpn",
        name: "ExpressVPN",
        badge: "native.pvBadgeHeadless",
        color: 0xda291c,
        mode: Mode::Adapter,
        auth: None,
        links: &[
            ("routesExt.providerSetupPage", "https://www.expressvpn.com/setup"),
            ("native.pvGluetun", "https://www.expressvpn.com/latest"),
        ],
        steps: &["native.pvExpress1", "native.pvExpress2", "native.pvExpress3"],
        note: "native.pvExpressNote",
    },
    Provider {
        id: "tailscale",
        name: "Tailscale",
        badge: "native.pvBadgeExitNode",
        color: 0x2563eb,
        mode: Mode::Exit,
        auth: None,
        links: &[
            ("routesExt.providerSetupPage", "https://login.tailscale.com/admin/machines"),
            ("native.pvGluetun", "https://tailscale.com/download"),
        ],
        steps: &["native.pvTail1", "native.pvTail2", "native.pvTail3"],
        note: "native.pvTailNote",
    },
    Provider {
        id: "tor",
        name: "Tor Onion Proxy",
        badge: "native.pvBadgeSocks",
        color: 0x7e22ce,
        mode: Mode::Tor,
        auth: None,
        links: &[
            ("routesExt.providerSetupPage", "https://www.torproject.org/download/"),
            ("native.pvGluetun", "https://www.torproject.org/download/tor/"),
        ],
        steps: &["native.pvTor1", "native.pvTor2", "native.pvTor3"],
        note: "native.pvTorNote",
    },
    Provider {
        id: "surfshark",
        name: "Surfshark",
        badge: "native.pvBadgeOneConf",
        color: 0x10b981,
        mode: Mode::Any,
        auth: Some(Auth::ConfSeed),
        links: &[
            ("routesExt.providerSetupPage", "https://my.surfshark.com/vpn/manual-setup/main/wireguard"),
            ("native.pvGluetun", "https://github.com/qdm12/gluetun-wiki/blob/main/setup/providers/surfshark.md"),
        ],
        steps: &["native.pvShark1", "native.pvPasteSingle", "native.pvShark3"],
        note: "native.pvSharkNote",
    },
    Provider {
        id: "airvpn",
        name: "AirVPN",
        badge: "native.pvBadgeOneConf",
        color: 0xf97316,
        mode: Mode::Any,
        auth: Some(Auth::ConfSeed),
        links: &[
            ("routesExt.providerSetupPage", "https://airvpn.org/generator/"),
            ("native.pvGluetun", "https://airvpn.org/apisettings/"),
        ],
        steps: &["native.pvAir1", "native.pvPasteKeepPsk", "native.pvAir3"],
        note: "native.pvAirNote",
    },
    Provider {
        id: "windscribe",
        name: "Windscribe",
        badge: "native.pvBadgeOneConf",
        color: 0xec4899,
        mode: Mode::Any,
        auth: Some(Auth::ConfSeed),
        links: &[
            ("routesExt.providerSetupPage", "https://windscribe.com/getconfig/wireguard"),
            ("native.pvGluetun", "https://github.com/qdm12/gluetun-wiki/blob/main/setup/providers/windscribe.md"),
        ],
        steps: &["native.pvWind1", "native.pvPasteKeepPsk", "native.pvWind3"],
        note: "native.pvWindNote",
    },
    Provider {
        id: "proton",
        name: "Proton VPN",
        badge: "WireGuard .conf",
        color: 0x8b5cf6,
        mode: Mode::Any,
        auth: None,
        links: &[
            ("routesExt.providerSetupPage", "https://account.protonvpn.com/downloads#wireguard-configuration"),
            ("native.pvGluetun", "https://github.com/qdm12/gluetun-wiki/blob/main/setup/providers/protonvpn.md"),
            ("Proton ConfGen (Go CLI)", "https://github.com/hatemosphere/protonvpn-wg-confgen"),
        ],
        steps: &["native.pvProton1", "native.pvProton2", "native.pvProton3"],
        note: "native.pvProtonNote",
    },
];
