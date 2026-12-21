"""Web push Firebase pentru tranzițiile noi în starea „Cumpărare acum”."""

import argparse
import datetime
import hashlib
import json
import os
import re

import requests

from shadow_parquet_store import R2Client, R2Config


FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
FCM_SEND_URL = "https://fcm.googleapis.com/v1/projects/{project_id}/messages:send"
BUY_NOW_VERDICT = "Candidat valid"
STATE_VERSION = 2
MARKET_PUSH_STATE_VERSION = 2
DEFAULT_MARKET_REPEAT_HOURS = {
    "romania_bvb": 4.0,
    "international": 4.0,
}


def _normalized_symbol(value):
    return str(value or "").strip().upper()


def _registration_tokens(value):
    """Normalizează lista de tokenuri FCM fără a le publica în loguri."""
    tokens = []
    raw_value = value
    if isinstance(value, (list, tuple, set)):
        raw_value = "\n".join(str(item or "") for item in value)
    for raw_token in str(raw_value or "").replace(",", "\n").splitlines():
        token = raw_token.strip()
        if len(token) < 40 or any(character.isspace() for character in token):
            continue
        if token not in tokens:
            tokens.append(token)
    return tokens


def _subscription_prefix(project):
    return f"market-scanner-push/v1/{project}/"


def _subscription_key(project, token):
    return _subscription_prefix(project) + hashlib.sha256(token.encode()).hexdigest() + ".json"


def _subscribers(client, project, legacy):
    # An inactive record suppresses even an old token in GitHub Secrets.
    targets = {_subscription_key(project, token): token for token in legacy}
    for key in client.list_keys(_subscription_prefix(project)):
        targets.pop(key, None)
        record = json.loads(client.get(key))
        if record.get("status") == "active":
            token = record.get("token")
            if (isinstance(token, str) and _registration_tokens(token) == [token]
                    and key == _subscription_key(project, token)):
                targets[key] = token
    return list(targets.values())


class _FirebaseError(RuntimeError):
    pass


class _Unregistered(_FirebaseError):
    pass


def _delivery_error(exc, client, project, token, invalid):
    if isinstance(exc, _Unregistered):
        invalid.add(token)
        if client:
            try:
                client.put(_subscription_key(project, token), b'{"status":"invalid"}',
                           content_type="application/json")
            except Exception:
                return "FCM UNREGISTERED, actualizarea abonamentului în R2 a eșuat"
        return "FCM UNREGISTERED"
    if isinstance(exc, _FirebaseError):
        return str(exc)
    return f"Livrare Firebase eșuată ({type(exc).__name__})"


def _check_firebase_response(response):
    try:
        response.raise_for_status()
    except requests.HTTPError:
        status = response.status_code
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        error = payload.get("error") if isinstance(payload, dict) else None
        error = error if isinstance(error, dict) else {}
        details = error.get("details")
        for detail in details if isinstance(details, list) else []:
            if (isinstance(detail, dict) and detail.get("@type")
                    == "type.googleapis.com/google.firebase.fcm.v1.FcmError"):
                code = str(detail.get("errorCode", ""))
                if status == 404 and code == "UNREGISTERED":
                    raise _Unregistered() from None
                if re.fullmatch(r"[A-Z_]{1,40}", code):
                    raise _FirebaseError(f"FCM HTTP {status} ({code})") from None
        raise _FirebaseError(f"FCM HTTP {status} fără cod FCM specific") from None


def _service_account_info(value):
    if isinstance(value, dict):
        info = dict(value)
    else:
        try:
            info = json.loads(str(value or ""))
        except (TypeError, ValueError, json.JSONDecodeError):
            return {}
    if not isinstance(info, dict):
        return {}
    if not info.get("project_id") or not info.get("private_key"):
        return {}
    if not info.get("client_email"):
        return {}
    return info


def _firebase_access_token(service_account_info):
    """Obține un token OAuth scurt folosind biblioteca oficială Google."""
    from google.auth.transport.requests import Request
    from google.oauth2 import service_account

    credentials = service_account.Credentials.from_service_account_info(
        service_account_info,
        scopes=[FCM_SCOPE],
    )
    credentials.refresh(Request())
    return credentials.token


def immediate_buy_symbols(result, candidates):
    """Întoarce exact simbolurile afișate de dashboard ca „Cumpărare acum”."""
    candidates_by_symbol = {
        _normalized_symbol(candidate.get("symbol")): candidate
        for candidate in (candidates or [])
        if _normalized_symbol(candidate.get("symbol"))
    }
    symbols = set()
    for recommendation in (result or {}).get("buy_recommendations", []):
        symbol = _normalized_symbol(recommendation.get("symbol"))
        candidate = candidates_by_symbol.get(symbol)
        if not candidate or recommendation.get("verdict") != BUY_NOW_VERDICT:
            continue
        filters_allow_action = (
            not candidate.get("requires_watchlist_filters", True)
            or candidate.get("strict_eligible", True)
        )
        if filters_allow_action:
            symbols.add(symbol)
    return sorted(symbols)


def buy_now_message(symbol):
    return f"Ordin de cumpărare acum: {_normalized_symbol(symbol)}."


def _send_firebase_text_notification(
    event_id,
    message,
    kind,
    registration_token,
    project_id,
    access_token,
    site_url,
    post,
    extra_data=None,
):
    event_id = str(event_id or "").strip()
    data = {
        "event_id": event_id,
        "kind": str(kind or "notification"),
    }
    data.update({
        str(key): str(value)
        for key, value in (extra_data or {}).items()
        if value is not None
    })
    payload = {
        "message": {
            "token": registration_token,
            "notification": {
                "title": "Market Scanner",
                "body": message,
            },
            "data": data,
            "webpush": {
                "headers": {
                    "Urgency": "high",
                    "TTL": "3600",
                },
                "fcm_options": {"link": site_url},
            },
        }
    }
    response = post(
        FCM_SEND_URL.format(project_id=project_id),
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; UTF-8",
        },
        json=payload,
        timeout=15,
    )
    _check_firebase_response(response)
    response_payload = response.json()
    message_id = response_payload.get("name")
    if not message_id:
        raise RuntimeError("Firebase nu a returnat ID-ul mesajului.")
    return str(message_id)


def _send_firebase_notification(
    symbol,
    registration_token,
    project_id,
    access_token,
    site_url,
    post,
):
    symbol = _normalized_symbol(symbol)
    return _send_firebase_text_notification(
        symbol,
        buy_now_message(symbol),
        "buy_now",
        registration_token,
        project_id,
        access_token,
        site_url,
        post,
        extra_data={"symbol": symbol},
    )


def actionable_market_signals(signals):
    """Selectează numai verdictele generale BUY/CUMPĂRĂ ale piețelor."""
    actionable = {}
    for item in signals or []:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip().lower()
        verdict = str(item.get("verdict") or "").strip()
        normalized_verdict = verdict.upper()
        if not key or not (
            normalized_verdict.startswith("BUY")
            or normalized_verdict in {"CUMPĂRĂ", "CUMPARA"}
        ):
            continue
        actionable[key] = {
            "key": key,
            "label": str(item.get("label") or key).strip(),
            "verdict": verdict,
        }
    return actionable


def market_buy_message(signal):
    label = str(signal.get("label") or "Piața").strip()
    verdict = str(signal.get("verdict") or "BUY").strip().upper()
    return f"{label}: {verdict}."


def market_buy_closed_message(signal):
    label = str(signal.get("label") or "Piața").strip()
    verdict = str(signal.get("verdict") or "NECUNOSCUT").strip().upper()
    return (
        f"Fereastra de cumpărare s-a închis — {label}. "
        f"Verdict curent: {verdict}."
    )


def _notification_time(value):
    try:
        parsed = datetime.datetime.fromisoformat(
            str(value or "").replace("Z", "+00:00")
        )
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed.astimezone(datetime.timezone.utc)


def send_new_market_buy_notifications(
    previous_state,
    signals,
    service_account_json=None,
    registration_tokens=None,
    site_url=None,
    post=None,
    access_token_factory=None,
    now=None,
    repeat_hours_by_market=None,
):
    """Alertează la intrarea în BUY și apoi cel mult o dată la 4 ore."""
    previous_state = (
        dict(previous_state) if isinstance(previous_state, dict) else {}
    )
    all_current = {}
    for item in signals or []:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip().lower()
        if not key:
            continue
        all_current[key] = {
            "key": key,
            "label": str(item.get("label") or key).strip(),
            "verdict": str(item.get("verdict") or "DATE INSUFICIENTE").strip(),
        }
    current = actionable_market_signals(signals)
    current_markets = set(current)
    previous_active_markets = {
        str(key).strip().lower()
        for key in previous_state.get("current_markets", [])
        if str(key).strip()
    }
    newly_closed_markets = (
        previous_active_markets - current_markets
    ) & set(all_current)
    pending_close_markets = {
        str(key).strip().lower()
        for key in previous_state.get("pending_close_markets", [])
        if str(key).strip()
    }
    pending_close_markets.update(newly_closed_markets)
    # Dacă piața a revenit la BUY înaintea reîncercării, alerta veche de
    # închidere nu mai este relevantă.
    pending_close_markets.difference_update(current_markets)
    previously_notified = (
        {
            str(key).strip().lower()
            for key in previous_state.get("notified_active_markets", [])
            if str(key).strip()
        }
        if previous_state.get("provider") == "firebase"
        else set()
    )
    still_notified = previously_notified & current_markets
    site_url = str(
        site_url
        or os.environ.get("FIREBASE_SITE_URL")
        or "https://ddanyro.github.io/market-scanner/"
    ).strip()
    post = post or requests.post
    now = now or datetime.datetime.now(datetime.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=datetime.timezone.utc)
    now = now.astimezone(datetime.timezone.utc)
    repeat_hours = dict(DEFAULT_MARKET_REPEAT_HOURS)
    repeat_hours.update({
        str(key).strip().lower(): max(float(value), 0.0)
        for key, value in (repeat_hours_by_market or {}).items()
    })
    previous_notification_times = {
        str(key).strip().lower(): str(value)
        for key, value in (
            previous_state.get("last_notified_at_by_market") or {}
        ).items()
        if str(key).strip() and value
    }
    pending_markets = []
    for market_key in sorted(current_markets):
        if market_key not in still_notified:
            pending_markets.append(market_key)
            continue
        last_notified = _notification_time(
            previous_notification_times.get(market_key)
        )
        interval = repeat_hours.get(market_key, 1.0)
        if (
            last_notified is None
            or (now - last_notified).total_seconds() >= interval * 3600
        ):
            pending_markets.append(market_key)
    errors = {}
    delivered_markets = []
    delivered_closed_markets = []

    try:
        account, tokens, access_token, registry = _delivery_configuration(
            service_account_json,
            registration_tokens,
            access_token_factory,
        )
    except Exception as exc:
        account, tokens, access_token, registry = {}, [], "", None
        errors["configuration"] = f"Configurare Firebase/R2 eșuată ({type(exc).__name__})"
    if registry is not None and not tokens:
        errors["configuration"] = "Niciun abonament activ. Deschide dashboardul pe dispozitiv."
    configured = bool(account and tokens and access_token)

    if configured:
        invalid = set()
        project_id = str(account["project_id"])
        for market_key in pending_markets:
            signal = current[market_key]
            token_errors = []
            sent_count = 0
            for registration_token in tokens:
                if registration_token in invalid:
                    continue
                try:
                    _send_firebase_text_notification(
                        market_key,
                        market_buy_message(signal),
                        "market_buy",
                        registration_token,
                        project_id,
                        access_token,
                        site_url,
                        post,
                        extra_data={
                            "market": market_key,
                            "verdict": signal["verdict"],
                        },
                    )
                    sent_count += 1
                except Exception as exc:
                    token_errors.append(_delivery_error(
                        exc, registry, project_id, registration_token, invalid
                    ))
            if sent_count:
                delivered_markets.append(market_key)
                still_notified.add(market_key)
                previous_notification_times[market_key] = now.isoformat()
            if token_errors:
                errors[market_key] = token_errors

        for market_key in sorted(pending_close_markets):
            signal = all_current.get(market_key)
            if not signal:
                continue
            token_errors = []
            sent_count = 0
            for registration_token in tokens:
                if registration_token in invalid:
                    continue
                try:
                    _send_firebase_text_notification(
                        f"{market_key}:closed",
                        market_buy_closed_message(signal),
                        "market_buy_closed",
                        registration_token,
                        project_id,
                        access_token,
                        site_url,
                        post,
                        extra_data={
                            "market": market_key,
                            "verdict": signal["verdict"],
                        },
                    )
                    sent_count += 1
                except Exception as exc:
                    token_errors.append(_delivery_error(
                        exc, registry, project_id, registration_token, invalid
                    ))
            if sent_count:
                delivered_closed_markets.append(market_key)
            if token_errors:
                errors[f"{market_key}:closed"] = token_errors

    pending_close_markets.difference_update(delivered_closed_markets)

    state_core = {
        "version": MARKET_PUSH_STATE_VERSION,
        "provider": "firebase",
        "current_markets": sorted(current_markets),
        "current_verdicts": {
            key: current[key]["verdict"] for key in sorted(current)
        },
        "notified_active_markets": sorted(still_notified),
        "pending_close_markets": sorted(pending_close_markets),
        "last_notified_at_by_market": {
            key: previous_notification_times[key]
            for key in sorted(still_notified)
            if key in previous_notification_times
        },
    }
    previous_core = {key: previous_state.get(key) for key in state_core}
    if state_core != previous_core:
        state_core["updated_at"] = now.isoformat()
    elif previous_state.get("updated_at"):
        state_core["updated_at"] = previous_state["updated_at"]
    if delivered_markets or delivered_closed_markets:
        state_core["last_delivery_at"] = now.isoformat()
        state_core["last_delivered_markets"] = delivered_markets
        state_core["last_closed_markets"] = delivered_closed_markets
    else:
        for key in (
            "last_delivery_at", "last_delivered_markets",
            "last_closed_markets",
        ):
            if previous_state.get(key):
                state_core[key] = previous_state[key]

    diagnostic = {
        "provider": "firebase",
        "status": (
            "configuration_missing"
            if not configured
            else "failed"
            if errors and not (delivered_markets or delivered_closed_markets)
            else "sent"
            if delivered_markets or delivered_closed_markets
            else "no_new_market_signals"
        ),
        "current_markets": sorted(current_markets),
        "pending_markets": pending_markets,
        "delivered_markets": delivered_markets,
        "closed_markets": sorted(newly_closed_markets),
        "delivered_closed_markets": delivered_closed_markets,
        "pending_close_markets": sorted(pending_close_markets),
        "target_count": len(tokens),
        "errors": errors,
    }
    return state_core, diagnostic


def _delivery_configuration(
    service_account_json=None,
    registration_tokens=None,
    access_token_factory=None,
):
    service_account_info = _service_account_info(
        service_account_json
        if service_account_json is not None
        else os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON")
    )
    tokens = _registration_tokens(
        registration_tokens
        if registration_tokens is not None
        else os.environ.get("FIREBASE_REGISTRATION_TOKENS")
    )
    registry = None
    if service_account_info and registration_tokens is None:
        config = R2Config.from_env()
        if config:
            registry = R2Client(config)
            tokens = _subscribers(registry, service_account_info["project_id"], tokens)
    if not service_account_info or not tokens:
        return {}, [], "", registry
    token_factory = access_token_factory or _firebase_access_token
    return (
        service_account_info,
        tokens,
        str(token_factory(service_account_info) or "").strip(),
        registry,
    )


def send_new_buy_now_notifications(
    previous_state,
    result,
    candidates,
    event_token=None,
    service_account_json=None,
    registration_tokens=None,
    site_url=None,
    post=None,
    access_token_factory=None,
    now=None,
):
    """Trimite o singură alertă FCM la intrarea în „Cumpărare acum”."""
    del event_token  # Păstrat în semnătură pentru compatibilitatea apelurilor.
    previous_state = (
        dict(previous_state) if isinstance(previous_state, dict) else {}
    )
    current_symbols = set(immediate_buy_symbols(result, candidates))
    previously_notified = (
        {
            _normalized_symbol(symbol)
            for symbol in previous_state.get("notified_active_symbols", [])
            if _normalized_symbol(symbol)
        }
        if previous_state.get("provider") == "firebase"
        else set()
    )
    still_notified = previously_notified & current_symbols
    pending_symbols = sorted(current_symbols - still_notified)
    site_url = str(
        site_url
        or os.environ.get("FIREBASE_SITE_URL")
        or "https://ddanyro.github.io/market-scanner/"
    ).strip()
    post = post or requests.post
    now = now or datetime.datetime.now(datetime.timezone.utc)
    errors = {}
    delivered_symbols = []

    try:
        account, tokens, access_token, registry = _delivery_configuration(
            service_account_json,
            registration_tokens,
            access_token_factory,
        )
    except Exception as exc:
        account, tokens, access_token, registry = {}, [], "", None
        errors["configuration"] = f"Configurare Firebase/R2 eșuată ({type(exc).__name__})"
    if registry is not None and not tokens:
        errors["configuration"] = "Niciun abonament activ. Deschide dashboardul pe dispozitiv."
    configured = bool(account and tokens and access_token)

    if configured:
        invalid = set()
        project_id = str(account["project_id"])
        for symbol in pending_symbols:
            token_errors = []
            sent_count = 0
            for registration_token in tokens:
                if registration_token in invalid:
                    continue
                try:
                    _send_firebase_notification(
                        symbol,
                        registration_token,
                        project_id,
                        access_token,
                        site_url,
                        post,
                    )
                    sent_count += 1
                except Exception as exc:
                    token_errors.append(_delivery_error(
                        exc, registry, project_id, registration_token, invalid
                    ))
            if sent_count:
                delivered_symbols.append(symbol)
                still_notified.add(symbol)
            if token_errors:
                errors[symbol] = token_errors

    state_core = {
        "version": STATE_VERSION,
        "provider": "firebase",
        "current_symbols": sorted(current_symbols),
        "notified_active_symbols": sorted(still_notified),
    }
    previous_core = {key: previous_state.get(key) for key in state_core}
    if state_core != previous_core:
        state_core["updated_at"] = now.isoformat()
    elif previous_state.get("updated_at"):
        state_core["updated_at"] = previous_state["updated_at"]

    if delivered_symbols:
        state_core["last_delivery_at"] = now.isoformat()
        state_core["last_delivered_symbols"] = delivered_symbols
    else:
        for key in ("last_delivery_at", "last_delivered_symbols"):
            if previous_state.get(key):
                state_core[key] = previous_state[key]

    diagnostic = {
        "provider": "firebase",
        "status": (
            "configuration_missing"
            if not configured
            else "failed"
            if errors and not delivered_symbols
            else "sent"
            if delivered_symbols
            else "no_new_orders"
        ),
        "current_symbols": sorted(current_symbols),
        "pending_symbols": pending_symbols,
        "delivered_symbols": delivered_symbols,
        "target_count": len(tokens),
        "errors": errors,
    }
    return state_core, diagnostic


def retry_cached_buy_now_notifications(
    state_path="dashboard_state.json",
    **delivery_options,
):
    """Reîncearcă imediat semnalele BUY restante din ultimul cache valid."""
    with open(state_path, "r", encoding="utf-8") as handle:
        dashboard_state = json.load(handle)
    cached_analysis = dashboard_state.get("last_portfolio_ai_analysis") or {}
    result = cached_analysis.get("result") or {}
    candidates = cached_analysis.get("buy_candidates") or []
    previous_state = dashboard_state.get("buy_now_push_state") or {}
    next_state, diagnostic = send_new_buy_now_notifications(
        previous_state,
        result,
        candidates,
        event_token=cached_analysis.get("generated_at"),
        **delivery_options,
    )
    if next_state != previous_state:
        dashboard_state["buy_now_push_state"] = next_state
        with open(state_path, "w", encoding="utf-8") as handle:
            json.dump(dashboard_state, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
    return diagnostic


def send_test_notification(
    symbol="TEST",
    registration_token=None,
    service_account_json=None,
    site_url=None,
    post=None,
    access_token_factory=None,
    now=None,
):
    """Trimite un push FCM de test independent de recomandările din cache."""
    symbol = _normalized_symbol(symbol) or "TEST"
    now = now or datetime.datetime.now(datetime.timezone.utc)
    try:
        account, tokens, access_token, registry = _delivery_configuration(
            service_account_json,
            registration_token,
            access_token_factory,
        )
    except Exception as exc:
        return {
            "provider": "firebase",
            "status": "configuration_invalid",
            "symbol": symbol,
            "message_ids": [],
            "error": f"Configurare Firebase/R2 eșuată ({type(exc).__name__})",
        }
    if not account or not tokens or not access_token:
        return {
            "provider": "firebase",
            "status": "configuration_missing",
            "symbol": symbol,
            "message_ids": [],
            "error": (
                "Lipsește contul de serviciu Firebase sau un abonament activ."
            ),
        }
    site_url = str(
        site_url
        or os.environ.get("FIREBASE_SITE_URL")
        or "https://ddanyro.github.io/market-scanner/"
    ).strip()
    message_ids = []
    errors = []
    for token in tokens:
        try:
            message_ids.append(
                _send_firebase_notification(
                    symbol,
                    token,
                    str(account["project_id"]),
                    access_token,
                    site_url,
                    post or requests.post,
                )
            )
        except Exception as exc:
            errors.append(_delivery_error(
                exc, registry, account["project_id"], token, set()
            ))
    return {
        "provider": "firebase",
        "status": "sent" if message_ids else "failed",
        "symbol": symbol,
        "message_ids": message_ids,
        "target_count": len(tokens),
        "error": "; ".join(errors) if errors else None,
        "sent_at": now.isoformat(),
    }


def main():
    parser = argparse.ArgumentParser(
        description="Trimite sau reîncearcă alerte BUY prin Firebase."
    )
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument(
        "--retry-state",
        metavar="FILE",
        help="Reîncearcă alertele din cache-ul dashboardului.",
    )
    action.add_argument(
        "--test-symbol",
        metavar="SYMBOL",
        help="Trimite imediat un push Firebase de test.",
    )
    parser.add_argument(
        "--registration-token",
        help="Țintește direct un token de înregistrare FCM.",
    )
    args = parser.parse_args()
    if args.retry_state:
        diagnostic = retry_cached_buy_now_notifications(args.retry_state)
        prefix = "Retry Firebase BUY: "
    else:
        diagnostic = send_test_notification(
            args.test_symbol,
            registration_token=args.registration_token or None,
        )
        prefix = "Test Firebase BUY: "
    print(prefix + json.dumps(diagnostic, ensure_ascii=False))


if __name__ == "__main__":
    main()
