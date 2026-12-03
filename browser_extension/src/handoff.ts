// Finishing a captcha the app handed to the browser (engine/challenge_handoff.py).
//
// The app opens the challenge page with a ticket in the URL fragment, which
// the site never receives. This runs before the page's own scripts: it takes
// the ticket and removes it from the address bar, persists it briefly in
// sessionStorage across challenge redirects/reloads, then waits for the
// captcha widget's answer and hands both to the background worker, which adds
// this origin's cookies and returns them to the app over native messaging.
// Nothing happens on pages the app did not open.

import {createBrowserAdapter,callApi} from './browserApi.ts';
import {report} from './diagnostics.ts';

const FRAGMENT = "mossdl-handoff";
const STORAGE_KEY = "mossdl:handoff";
const TICKET_TTL_MS = 15 * 60 * 1000;
const ANSWER_FIELDS = ["cf-turnstile-response", "g-recaptcha-response", "h-captcha-response"];

type HandoffTicket = { ticket: string; challengeId: string; generation: number; expiresAt: number };

function clearStoredTicket(): void {
  try { globalThis.sessionStorage?.removeItem(STORAGE_KEY); } catch { /* ignore storage restrictions */ }
}

function takeTicket(): HandoffTicket | null {
  const params = new URLSearchParams(location.hash.slice(1));
  const ticket = params.get(FRAGMENT);
  const challengeId = params.get("mossdl-c");
  const generation = Number(params.get("mossdl-g"));
  if (ticket && challengeId && params.has("mossdl-g") && Number.isInteger(generation) && generation >= 0) {
    // Out of the address bar and history before the site can read it.
    for (const key of [FRAGMENT, "mossdl-c", "mossdl-g"]) params.delete(key);
    history.replaceState(history.state, "", location.pathname + location.search + (params.size ? "#" + params.toString() : ""));
    const entry: HandoffTicket = { ticket, challengeId, generation, expiresAt: Date.now() + TICKET_TTL_MS };
    try { globalThis.sessionStorage?.setItem(STORAGE_KEY, JSON.stringify(entry)); } catch { /* ignore */ }
    return entry;
  }
  try {
    const raw = globalThis.sessionStorage?.getItem(STORAGE_KEY);
    if (!raw) return null;
    const saved = JSON.parse(raw) as Partial<HandoffTicket>;
    if (
      typeof saved.ticket === "string" &&
      typeof saved.challengeId === "string" &&
      typeof saved.generation === "number" &&
      typeof saved.expiresAt === "number" &&
      saved.expiresAt > Date.now()
    ) {
      return saved as HandoffTicket;
    }
    clearStoredTicket();
  } catch { /* ignore */ }
  return null;
}

function answer(): string | null {
  for (const name of ANSWER_FIELDS) {
    for (const field of Array.from(document.getElementsByName(name))) {
      const value = (field as HTMLInputElement | HTMLTextAreaElement).value;
      if (value && value.length > 20) return value;
    }
  }
  return null;
}

const handoff = window.top === window ? takeTicket() : null;
if (handoff) {
  const adapter = createBrowserAdapter();
  let sent = false;
  let inFlight = false;
  let attempts = 0;
  const send = async () => {
    if (Date.now() > handoff.expiresAt) {
      clearStoredTicket();
      observer.disconnect();
      return;
    }
    const token = answer();
    if (sent || inFlight || !token || attempts >= 3) return;
    inFlight = true;
    attempts++;
    try {
      const response = await callApi(adapter, adapter.runtime, "sendMessage", {
        type: "challenge_solved",
        ticket: handoff.ticket,
        challengeId: handoff.challengeId,
        generation: handoff.generation,
        token,
      });
      if (!response?.success) throw new Error("Handoff not accepted");
      sent = true;
      clearStoredTicket();
      observer.disconnect();
    } catch {
      report("handoff_failed", "app_not_ready_or_ticket_rejected");
    } finally {
      inFlight = false;
    }
  };
  const observer = new MutationObserver(send);
  const start = () => {
    observer.observe(document.documentElement, { subtree: true, childList: true, attributes: true, attributeFilter: ["value"] });
    // Widgets set .value without an attribute change; a light poll covers that.
    const poll = window.setInterval(() => { send(); if (sent) window.clearInterval(poll); }, 1000);
    window.setTimeout(() => { window.clearInterval(poll); clearStoredTicket(); observer.disconnect(); }, Math.max(1000, handoff.expiresAt - Date.now()));
  };
  if (document.documentElement) start();
  else document.addEventListener("DOMContentLoaded", start, { once: true });
}
