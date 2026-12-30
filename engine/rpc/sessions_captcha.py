"""RPC handlers for the sessions_captcha domain (extracted from EngineService._dispatch_internal)."""
from __future__ import annotations

from typing import Any
import json
import logging
from .. import captcha_turn
from .. import challenge_lifecycle
from .. import server_down
from .. import task_stops
from ..captcha import CaptchaChallenge
from ..captcha import solution_token
from ..service_common import _normalize_input_url
from ..service_common import _redact_diagnostic
from ..telemetry import spawn_thread_with_context
from ..url_cleanup import strip_tracking_params
from uuid import uuid4
import asyncio
import time

logger = logging.getLogger("engine.service")

METHODS: tuple[str, ...] = (
    "debrid_unlock",
    "list_accounts",
    "account_create",
    "account_update",
    "save_account",
    "account_delete",
    "google_oauth_get_auth_url",
    "account_health",
    "select_account",
    "account_select",
    "account_quota",
    "delete_account",
    "account_health_check",
    "authenticate_account",
    "refresh_account",
    "browser_sessions_list",
    "browser_session_clear",
    "session_register",
    "session_status",
    "session_refresh",
    "provider_account_login",
    "provider_account_refresh",
    "provider_account_logout",
    "captcha_list_pending",
    "captcha_get_challenge",
    "captcha_get_active_ui",
    "captcha_solve",
    "captcha_handoff_open",
    "captcha_handoff_return",
    "package_challenges",
    "solve_multipart_captcha",
    "captcha_skip",
    "captcha_report_result",
    "captcha_get_config",
    "captcha_set_config",
    "captcha_check_balance",
    "captcha_loopback_url",
    "clearcote_status",
    "clearcote_install",
    "clearcote_install_start",
    "clearcote_install_progress",
    "clearcote_uninstall",
    "camoufox_status",
    "camoufox_install",
    "camoufox_install_start",
    "camoufox_install_progress",
    "camoufox_uninstall",
    "node_driver_status",
    "stealth_browsers_install_start",
    "stealth_browsers_install_progress",
    "stealth_sandbox_enter",
    "stealth_sandbox_exit",
    "stealth_sandbox_status",
    "flaresolverr_check_health",
    "flaresolverr_configure",
    "flaresolverr_resolve",
    "audio_solver_configure",
    "provider_list_quota_locks",
)


def handle(self: Any, method: str, params: dict[str, Any]) -> Any:
    if method == "debrid_unlock":
        from ..debrid import ALL_DEBRID_PROVIDERS, create_unlocker, mask_direct_url
        url = _normalize_input_url(params.get("url"))
        wanted = str(params.get("provider_id") or "").strip().lower()
        accounts = [
            acc for acc in self.store.list_accounts()
            if acc.get("enabled", True)
            and str(acc.get("provider_id") or "").lower() in ALL_DEBRID_PROVIDERS
            and (not wanted or str(acc.get("provider_id") or "").lower() == wanted)
        ]
        if not accounts:
            raise ValueError("no enabled debrid account configured")
        acc = accounts[0]
        provider_id = str(acc["provider_id"]).lower()
        secret_ref = str(acc.get("credential_ref") or acc.get("secret_ref") or "")
        token = self.secrets.resolve_operation(secret_ref) if secret_ref else ""
        if not token:
            raise ValueError(f"debrid account for {provider_id} has no stored API token")
        unlocker = create_unlocker(provider_id)
        res = unlocker.unlock(url, token)
        self.telemetry.info(
            "debrid_unlock",
            f"Unlocked via {provider_id}: {mask_direct_url(res.direct_url)}",
            provider=provider_id,
        )
        return {
            "unlocked": True,
            "provider_id": provider_id,
            "filename": res.filename,
            "size": res.size,
            "host": res.host,
            "masked_url": mask_direct_url(res.direct_url),
        }
    if method == "list_accounts":
        return [self._account_public(item) for item in self.store.list_accounts(params.get("provider_id"))]
    if method in {"account_create", "account_update"}:
        account = dict(params)
        verify_live = bool(account.pop("verify", False))
        secret_value = account.pop("secret_value", None)
        if secret_value is not None:
            if not str(secret_value).strip():
                raise ValueError("secret_value must not be empty")
            if verify_live and account.get("provider_id"):
                raw_secret = str(secret_value).strip()
                auth_secrets: dict[str, Any] = {}
                if raw_secret.startswith("{") and raw_secret.endswith("}"):
                    try:
                        parsed_secret = json.loads(raw_secret)
                        if isinstance(parsed_secret, dict):
                            auth_secrets = parsed_secret
                    except Exception:
                        auth_secrets = {"api_token": raw_secret}
                else:
                    auth_secrets = {"api_token": raw_secret}
                auth_info = self.plugins.authenticate(account["provider_id"], {"account": account, "secrets": auth_secrets})
                account["state"] = "verified"
                account["health"] = {**(account.get("health") or {}), **(auth_info if isinstance(auth_info, dict) else {})}
            account["credential_ref"] = self.secrets.put(str(secret_value), kind=account.get("account_type", "credential"))
        if not account.get("id"):
            account["id"] = str(uuid4())
        if method == "account_create":
            account.setdefault("state", "unverified")
        if not account.get("provider_id") or not account.get("credential_ref"):
            raise ValueError("provider_id and credential_ref are required")
        if not str(account["credential_ref"]).startswith(("keychain://", "secret://")):
            raise ValueError("credential_ref must be an opaque keychain:// or secret:// reference")
        self.store.save_account(account)
        result = next(item for item in self.store.list_accounts(account["provider_id"]) if item["id"] == account["id"])
        self.events.emit("AccountChanged", None, {"account_id": account["id"], "provider_id": account["provider_id"], "operation": method})
        return self._account_public(result)
    if method == "save_account":
        account = dict(params)
        if not account.get("id") or not account.get("provider_id") or not account.get("credential_ref"):
            raise ValueError("account id, provider_id, and credential_ref are required")
        if not str(account["credential_ref"]).startswith(("keychain://", "secret://")):
            raise ValueError("credential_ref must be an opaque keychain:// or secret:// reference")
        self.store.save_account(account)
        return self._account_public(next(item for item in self.store.list_accounts(account["provider_id"]) if item["id"] == account["id"]))
    if method == "account_delete":
        account_id = params["account_id"]
        existing = next((item for item in self.store.list_accounts() if item["id"] == account_id), None)
        if existing:
            if existing.get("credential_ref"):
                try:
                    self.secrets.delete(existing["credential_ref"])
                except Exception:
                    pass
            self.store.delete_account(account_id)
            self.events.emit("AccountChanged", None, {"account_id": account_id, "operation": "account_delete"})
            return {"deleted": account_id}
        return {"deleted": None}
    if method == "google_oauth_get_auth_url":
        import urllib.parse as _u_parse
        client_id = params.get("client_id") or "1072944744833-av34e3vvh4h86uh3g3289v9qf461v8ve.apps.googleusercontent.com"
        redirect_uri = params.get("redirect_uri") or "urn:ietf:wg:oauth:2.0:oob"
        scope = _u_parse.quote("https://www.googleapis.com/auth/drive.readonly")
        auth_url = (
            f"https://accounts.google.com/o/oauth2/v2/auth?"
            f"client_id={_u_parse.quote(client_id)}&"
            f"redirect_uri={_u_parse.quote(redirect_uri)}&"
            f"response_type=code&"
            f"scope={scope}&"
            f"access_type=offline&prompt=consent"
        )
        return {"auth_url": auth_url, "client_id": client_id, "scope": "drive.readonly"}
    if method == "account_health":
        account = next((item for item in self.store.list_accounts(params.get("provider_id"))
                        if item["id"] == params["account_id"]), None)
        if not account:
            raise KeyError("account not found")
        now = time.time()
        expired = account.get("expires_at") is not None and float(account["expires_at"]) <= now
        quarantined = account.get("quarantine_until") is not None and float(account["quarantine_until"]) > now
        state = "expired" if expired else ("quarantined" if quarantined else account.get("state", "unknown"))
        self.store.update_account_health(account["id"], state, account.get("last_error"), account.get("health", {}), now)
        return self._account_public(next(item for item in self.store.list_accounts(account["provider_id"]) if item["id"] == account["id"]))
    if method == "select_account":
        provider_id = params["provider_id"]
        now = time.time()
        candidates = [item for item in self.store.list_accounts(provider_id)
                      if item.get("enabled") and item.get("state") not in {"disabled", "expired", "invalid"}
                      and not (item.get("quarantine_until") is not None and float(item["quarantine_until"]) > now)
                      and (item.get("expires_at") is None or float(item["expires_at"]) > now)
                      and (item.get("quota_bytes") is None or int(item.get("used_bytes", 0)) < int(item["quota_bytes"]))]
        override = params.get("account_id")
        if override:
            candidates = [item for item in candidates if item["id"] == override]
        candidates.sort(key=lambda item: (item.get("state") != "healthy", -int(item.get("priority", 0)),
                                          item.get("used_bytes", 0), item["id"]))
        selected = candidates[0] if candidates else None
        return self._account_public(selected) if selected else None
    if method == "account_select":
        return self.dispatch("select_account", params)
    if method == "account_quota":
        account = next((item for item in self.store.list_accounts(params.get("provider_id"))
                        if item["id"] == params["account_id"]), None)
        if not account:
            raise KeyError("account not found")
        quota, used = account.get("quota_bytes"), int(account.get("used_bytes", 0))
        return {"account_id": account["id"], "quota_bytes": quota, "used_bytes": used,
                "remaining_bytes": None if quota is None else max(0, int(quota) - used),
                "quota_reset_at": account.get("quota_reset_at")}
    if method == "delete_account":
        return self.dispatch("account_delete", {"account_id": params.get("account_id") or params["id"]})
    if method == "account_health_check":
        return self.dispatch("account_health", params)
    if method == "authenticate_account":
        account = next((item for item in self.store.list_accounts(params.get("provider_id"))
                        if item["id"] == params["account_id"]), None)
        if not account:
            raise KeyError("account not found")
        result = self.plugins.authenticate(account["provider_id"], {"account": account, "secrets": params.get("secrets", {})})
        account["state"], account["last_error"] = "healthy", None
        self.store.save_account(account)
        return result
    if method == "refresh_account":
        account = next((item for item in self.store.list_accounts(params.get("provider_id"))
                        if item["id"] == params["account_id"]), None)
        if not account:
            raise KeyError("account not found")
        self.store.update_account_refresh(account["id"], "refreshing", error=None)
        try:
            result = self.plugins.authenticate(account["provider_id"], {
                "account": account, "mode": "refresh", "secrets": params.get("secrets", {})})
        except Exception as exc:
            self.store.update_account_refresh(account["id"], "failed", error=_redact_diagnostic(str(exc)))
            raise
        if isinstance(result, dict):
            for key in ("expires_at", "quota_bytes", "quota_reset_at", "health"):
                if key in result:
                    account[key] = result[key]
        account["state"], account["last_error"], account["refresh_state"] = "healthy", None, "active"
        self.store.save_account(account)
        return next(item for item in self.store.list_accounts(account["provider_id"]) if item["id"] == account["id"])
    if method == "browser_sessions_list":
        return {"sessions": self.list_browser_login_sessions()}
    if method == "browser_session_clear":
        return self.clear_browser_login_session(str(params.get("domain") or ""))
    if method == "session_register":
        return self.session_broker.register(params["reference"], params["provider_id"], params.get("expires_at"), params.get("account_ref"))
    if method == "session_status":
        return self.session_broker.status(params["reference"])
    if method == "session_refresh":
        return self.session_broker.refresh(params["reference"], expires_at=params.get("expires_at"),
                                           state=params.get("state", "active"))
    if method in {"provider_account_login", "provider_account_refresh", "provider_account_logout"}:
        return self._mullvad_account(method, params)
    if method == "captcha_list_pending":
        return self.captcha.list_pending_challenges(params.get("task_id"))
    if method == "captcha_get_challenge":
        challenge = self.captcha.get_challenge(params["challenge_id"])
        if not challenge:
            raise KeyError("captcha challenge not found")
        return challenge.to_dict()
    if method == "captcha_get_active_ui":
        return self.captcha.get_active_ui_challenge()
    if method == "captcha_solve":
        challenge_id = params["challenge_id"]
        solution = params.get("solution", {})
        solver_id = params.get("solver_id", "interactive_ui")
        challenge = self.captcha.get_challenge(challenge_id)
        if challenge is not None and params.get("generation") is not None:
            refused = challenge_lifecycle.command_outcome(challenge, int(params["generation"]))
            if refused:
                return {"success": False, "challenge_id": challenge_id, "outcome": refused,
                        "lifecycle": challenge_lifecycle.projection(challenge)}

        if not challenge:
            # Fallback for browser_handoff tasks which don't create a formal captcha challenge
            fallback_task = self.store.get(challenge_id)
            if fallback_task and fallback_task.state == "needs_user":
                from ..captcha import CaptchaChallenge
                f_params = dict(fallback_task.user_challenge or {})
                if "page_url" not in f_params and "url" not in f_params:
                    f_params["page_url"] = fallback_task.source_url
                    f_params["url"] = fallback_task.source_url
                challenge = CaptchaChallenge(id=challenge_id, task_id=fallback_task.id, params=f_params)

        if challenge is not None and task_stops.drop_answer(self, challenge.task_id, challenge):
            return {"success": False, "challenge_id": challenge_id, "outcome": "closed"}

        # If no pre-solved payload supplied (e.g. user clicked Solve in UI), run automated solver in background
        is_manual = False
        if isinstance(solution, dict):
            is_manual = any(bool(v) for v in solution.values())
        elif solution:
            is_manual = True

        if not is_manual and challenge is not None and (challenge.params or {}).get("image_data"):
            # The browser would answer "cleared", which the site then receives as the code.
            return {"success": False, "challenge_id": challenge_id, "outcome": "text_required"}

        # Package challenges route through the single idempotent package solver so
        # repeated clicks reuse one Clearcote run and every member resumes together.
        if challenge is not None:
            challenge_group = (challenge.params or {}).get("group_id")
            if challenge_group:
                challenge_host = (challenge.params or {}).get("origin_host") or ""
                challenge_url = (challenge.params or {}).get("page_url") or (challenge.params or {}).get("url") or ""
                # Name the challenge so this path shares a dedupe key with an
                # armed auto-solve. Without it the two routes key differently
                # and both launch Clearcote for the same challenge.
                if is_manual:
                    return self._solve_package_captcha(challenge_group, challenge_host, challenge_url,
                                                      solution=solution, solver_id=solver_id,
                                                      challenge_id=challenge.id)
                return self._solve_package_captcha(challenge_group, challenge_host, challenge_url,
                                                   challenge_id=challenge.id)

        if not is_manual:
            task = self.store.get(challenge.task_id) if challenge and challenge.task_id else None
            if task:
                task.user_challenge = {
                    **(task.user_challenge or {}),
                    "solver_active": True,
                    "solver_engine": None, "solver_stage": "solver_queued", "solver_error": None,
                }
                self.store.save(task)
                self.events.emit("TaskUpdated", task.id, {"user_challenge": task.user_challenge})

            def _bg_solve_worker() -> None:
                try:
                    from ..browser_solver import solver_daemon
                    self._bind_route_of(task)
                    target_url = (challenge.params or {}).get("page_url") or (challenge.params or {}).get("url") if challenge else ""
                    if not target_url and task and task.source_url:
                        target_url = task.source_url
                    if not target_url:
                        raise ValueError("No target URL for the browser solver")
                    cookies = (challenge.params or {}).get("cookies") if challenge else None
                    task_id = challenge.task_id if challenge else None
                    if challenge is not None and bool((challenge.params or {}).get("provider_resume")):
                        res = solver_daemon.solve_challenge_sync(
                            target_url, 90.0, cookies, task_id, completion_mode="token",
                        )
                    else:
                        res = solver_daemon.solve_challenge_sync(target_url, 90.0, cookies, task_id)
                    if task_stops.drop_answer(self, task_id, challenge):
                        return
                    if res.get("success"):
                        token_val = res.get("turnstile_token") or (res.get("cookies") or {}).get("cf_clearance") or "cleared"
                        sol = {
                            "token": token_val,
                            "turnstile_token": res.get("turnstile_token"),
                            "cf-turnstile-response": token_val,
                            "cf_clearance": (res.get("cookies") or {}).get("cf_clearance"),
                            "cookies": res.get("cookies", {}),
                            "engine": res.get("engine", "Clearcote"),
                            "direct_url": res.get("direct_url"),
                        }
                        self.captcha.solve_challenge(challenge_id, sol, "clearcote")
                        if task and task.id:
                            if res.get("direct_url"):
                                sol["direct_url"] = res["direct_url"]
                            self._resume_after_answer(task, challenge, sol)
                    elif res.get("server_status"):
                        server_down.hand_over(self, task.id, res["server_status"])
                    else:
                        captcha_turn.give_up(self, task, challenge, res.get("error") or "Automated solve failed")
                except Exception as exc:
                    logger.warning("Background captcha solve worker failed: %s", exc)
                    if task_stops.drop_answer(self, task.id if task else None, challenge):
                        return
                    captcha_turn.give_up(self, task, challenge, str(exc))

            spawn_thread_with_context(_bg_solve_worker, daemon=True, name="captcha-bg-solve")
            return {"success": True, "challenge_id": challenge_id, "started": True, "solver_active": True}

        success = self.captcha.solve_challenge(challenge_id, solution, solver_id)
        if success and challenge and challenge.task_id:
            task = self.store.get(challenge.task_id)
            if task:
                self._resume_after_answer(task, challenge, solution if isinstance(solution, dict) else {"token": solution})
        return {"success": success, "challenge_id": challenge_id,
                "token_received": bool(solution_token(solution)) if success else False}
    if method == "captcha_handoff_open":
        return self.handoffs.open(params["challenge_id"], params.get("generation"), str(params.get("profile") or "default"))
    if method == "captcha_handoff_return":
        result = self.handoffs.redeem(params.get("handoff"))
        if result["outcome"] == "accepted" and result.get("task_id"):
            task = self.store.get(result["task_id"])
            challenge = self.captcha.get_challenge(result["challenge_id"])
            if task and challenge and challenge.solution:
                self._resume_after_answer(task, challenge, challenge.solution)
        return result
    if method == "package_challenges":
        return self._package_challenge_summary(str(params["group_id"]))
    if method == "solve_multipart_captcha":
        group_id = params.get("group_id") or params.get("groupId") or ""
        target_host = (params.get("host") or "").lower().strip()
        page_url = params.get("page_url") or params.get("pageUrl") or ""
        return self._solve_package_captcha(group_id, target_host, page_url, solver_id="clearcote")
    if method == "captcha_skip":
        challenge_id = params["challenge_id"]
        scope = params.get("scope", "single")
        skipped = self.captcha.get_challenge(challenge_id)
        if skipped is not None and params.get("generation") is not None:
            refused = challenge_lifecycle.command_outcome(skipped, int(params["generation"]))
            if refused and refused != "duplicate":
                return {"success": False, "challenge_id": challenge_id, "outcome": refused}
        success = self.captcha.skip_challenge(challenge_id, scope)
        self.handoffs.cancel(challenge_id)
        return {"success": success, "challenge_id": challenge_id, "scope": scope}
    if method == "captcha_report_result":
        challenge_id = params["challenge_id"]
        valid = bool(params.get("valid", True))
        reported = self.captcha.get_challenge(challenge_id)
        if reported is not None and challenge_lifecycle.state_of(reported) == challenge_lifecycle.VERIFYING:
            verifier = self.captcha.verifier
            (verifier.accept if valid else verifier.reject)(challenge_id, str(params.get("evidence") or "reported by the caller"))
        else:
            self.captcha.report_result(challenge_id, valid)
        return {"reported": True, "challenge_id": challenge_id, "valid": valid}
    if method == "captcha_get_config":
        return self.captcha.get_config()
    if method == "captcha_set_config":
        config = params.get("config", params)
        answer = self.captcha.set_config(config)
        # These three also have a switch in Settings, which is applied at every start: keep both the same.
        shared = {"audio_speech": "captchaAudio", "flaresolverr": "captchaFlare", "twocaptcha": "captcha2captcha"}
        touched = {item.get("id") for item in config.get("solvers", []) if "enabled" in item or item.get("api_key")}
        switches = {shared[s["id"]]: s["enabled"] for s in answer["solvers"] if s["id"] in touched and s["id"] in shared}
        for name, switch in (("sound_enabled", "captchaSound"), ("auto_skip_timeout", "captchaAutoSkip"), ("auto_open_browser", "captchaAutoOpenManual")):
            if name in config:
                switches[switch] = bool(config[name])
        if switches:
            self._save_ui_settings({"captcha": switches})
        return answer
    if method == "captcha_check_balance":
        solver_id = params.get("solver_id", "twocaptcha")
        for s in self.captcha.solvers:
            if s.solver_id == solver_id and hasattr(s, "get_balance"):
                balance = asyncio.run_coroutine_threadsafe(s.get_balance(), self._loop).result(timeout=10)
                return {"solver_id": solver_id, "balance": balance}
        raise ValueError(f"{solver_id} has no balance to check")
    if method == "captcha_loopback_url":
        challenge_id = params["challenge_id"]
        return {"url": self.captcha.loopback_solver.get_url(challenge_id)}
    if method == "clearcote_status":
        from .. import clearcote_manager, node_driver_manager
        if params.get("sandbox_dir"):
            node_driver_manager.attach_fresh_sandbox(params["sandbox_dir"])
            clearcote_manager._VERIFIED_EXE_CACHE.clear()
        return clearcote_manager.get_clearcote_status()
    if method == "clearcote_install":
        from ..clearcote_manager import install_clearcote
        return install_clearcote()
    if method == "clearcote_install_start":
        from ..clearcote_manager import install_job
        return install_job.start()
    if method == "clearcote_install_progress":
        from ..clearcote_manager import install_job
        return install_job.snapshot()
    if method == "clearcote_uninstall":
        from ..clearcote_manager import uninstall_clearcote
        return {"uninstalled": uninstall_clearcote()}
    if method == "camoufox_status":
        from .. import camoufox_manager, node_driver_manager
        if params.get("sandbox_dir"):
            node_driver_manager.attach_fresh_sandbox(params["sandbox_dir"])
            camoufox_manager._VERIFIED_EXE_CACHE.clear()
        return camoufox_manager.get_camoufox_status()
    if method == "camoufox_install":
        from ..camoufox_manager import install_camoufox
        return install_camoufox()
    if method == "camoufox_install_start":
        from ..camoufox_manager import install_job
        return install_job.start()
    if method == "camoufox_install_progress":
        from ..camoufox_manager import install_job
        return install_job.snapshot()
    if method == "camoufox_uninstall":
        from ..camoufox_manager import uninstall_camoufox
        return {"uninstalled": uninstall_camoufox()}
    if method == "node_driver_status":
        from .. import node_driver_manager
        if params.get("sandbox_dir"):
            node_driver_manager.attach_fresh_sandbox(params["sandbox_dir"])
        return node_driver_manager.get_node_driver_status()
    if method == "stealth_browsers_install_start":
        from ..stealth_installer import stealth_install_job
        return stealth_install_job.start(params.get("targets"), sandbox_dir=params.get("sandbox_dir"))
    if method == "stealth_browsers_install_progress":
        from ..stealth_installer import stealth_install_job
        return stealth_install_job.snapshot()
    if method == "stealth_sandbox_enter":
        from .. import camoufox_manager, clearcote_manager, node_driver_manager
        from ..stealth_installer import stealth_install_job
        clearcote_manager._VERIFIED_EXE_CACHE.clear()
        camoufox_manager._VERIFIED_EXE_CACHE.clear()
        stealth_install_job.reset()
        return node_driver_manager.enter_fresh_sandbox()
    if method == "stealth_sandbox_exit":
        from .. import camoufox_manager, clearcote_manager, node_driver_manager
        from ..stealth_installer import stealth_install_job
        if params.get("sandbox_dir") and not node_driver_manager.is_fresh_sandbox_active():
            node_driver_manager.attach_fresh_sandbox(params["sandbox_dir"])
        res = node_driver_manager.exit_fresh_sandbox()
        clearcote_manager._VERIFIED_EXE_CACHE.clear()
        camoufox_manager._VERIFIED_EXE_CACHE.clear()
        stealth_install_job.reset()
        return res
    if method == "stealth_sandbox_status":
        from ..node_driver_manager import get_fresh_sandbox_root
        root = get_fresh_sandbox_root()
        return {"active": root is not None, "sandbox_dir": str(root) if root is not None else None}
    if method == "flaresolverr_check_health":
        is_alive = self.flaresolverr.is_available()
        health_info = None
        if is_alive:
            future = asyncio.run_coroutine_threadsafe(self.flaresolverr.get_health(), self._loop)
            try:
                health_info = future.result(timeout=5)
            except Exception:
                pass
        return {"available": is_alive, "endpoint": self.flaresolverr.endpoint, "health": health_info}
    if method == "flaresolverr_configure":
        if "endpoint" in params:
            self.flaresolverr.endpoint = str(params["endpoint"]).rstrip("/")
            self.store.set_setting("flaresolverr_endpoint", self.flaresolverr.endpoint)
        return {"configured": True, "endpoint": self.flaresolverr.endpoint, "available": self.flaresolverr.is_available()}
    if method == "flaresolverr_resolve":
        future = asyncio.run_coroutine_threadsafe(
            self.flaresolverr.resolve(
                url=strip_tracking_params(params["url"]),
                method=params.get("method", "GET"),
                post_data=params.get("post_data"),
                max_timeout_ms=int(params.get("max_timeout_ms", 60000)),
            ),
            self._loop,
        )
        resolution = future.result(timeout=70)
        from dataclasses import asdict
        return asdict(resolution)
    if method == "audio_solver_configure":
        solver = getattr(self.captcha, "audio_solver", None)
        if solver:
            if "speech_service" in params:
                solver.speech_service = params["speech_service"]
            if "wit_api_key" in params:
                solver.wit_api_key = params["wit_api_key"]
            if "google_api_key" in params:
                solver.google_api_key = params["google_api_key"]
            if "enabled" in params:
                solver.enabled = bool(params["enabled"])
            return {"configured": True, "speech_service": solver.speech_service, "enabled": solver.enabled}
        return {"configured": False, "error": "audio solver not found"}
    if method == "provider_list_quota_locks":
        task_id = params.get("task_id")
        attempts = self.store.list_provider_attempts(task_id) if task_id else []
        return [row for row in attempts if row.get("outcome") == "quota_exceeded"]
    raise KeyError(f"unknown engine method: {method}")
