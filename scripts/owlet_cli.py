#!/usr/bin/env python3
"""Standalone Owlet cloud probe / connector validation CLI.

This talks to the same endpoints as the Home Assistant integration (it re-uses
the integration's ``api``, ``ayla`` and ``extract`` modules) but only requires
``aiohttp`` -- Home Assistant does not need to be installed.

Examples
--------
    OWLET_EMAIL=me@example.com OWLET_PASSWORD=secret \
        python scripts/owlet_cli.py

    python scripts/owlet_cli.py --email me@example.com --password secret \
        --region eu --no-ayla --json

    python scripts/owlet_cli.py --email me@example.com --password secret \
        --dump owlet_dump.json

``--dump`` writes raw API payloads (which contain personal data) to a file
for debugging / verifying the connector against a real account.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import os
import pathlib
import sys
import types
from datetime import date, datetime, timedelta, timezone
from typing import Any


def _load_modules():
    """Import the integration's pure-python modules without loading HA glue."""
    pkg_dir = (
        pathlib.Path(__file__).resolve().parent.parent
        / "custom_components"
        / "owlet_connect"
    )
    if "owlet_connect" not in sys.modules:
        pkg = types.ModuleType("owlet_connect")
        pkg.__path__ = [str(pkg_dir)]  # type: ignore[attr-defined]
        sys.modules["owlet_connect"] = pkg
    const = importlib.import_module("owlet_connect.const")
    api = importlib.import_module("owlet_connect.api")
    ayla = importlib.import_module("owlet_connect.ayla")
    extract = importlib.import_module("owlet_connect.extract")
    return const, api, ayla, extract


def _json_default(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, set):
        return sorted(value)
    return str(value)


def _local_timezone() -> str:
    tz = os.environ.get("TZ")
    if tz:
        return tz
    try:
        import time

        return time.tzname[0] or "UTC"
    except Exception:  # noqa: BLE001
        return "UTC"


async def _async_run(args: argparse.Namespace) -> int:
    import aiohttp

    const, api, ayla, extract = _load_modules()

    environment = const.ENVIRONMENTS[args.region]
    email = args.email or os.environ.get("OWLET_EMAIL", "")
    password = args.password or os.environ.get("OWLET_PASSWORD", "")
    if not email or not password:
        print(
            "error: provide --email/--password or set OWLET_EMAIL/OWLET_PASSWORD",
            file=sys.stderr,
        )
        return 2

    timezone_name = args.timezone or _local_timezone()
    temperature_unit = args.temperature_unit.upper()[:1] or "F"
    today = date.today()
    dump: dict[str, Any] = {
        "region": args.region,
        "profile": {},
    }
    summary: dict[str, Any] = {
        "region": args.region,
        "uid": None,
        "profiles": {},
        "services": [],
        "ayla": {},
    }

    timeout = aiohttp.ClientTimeout(total=60)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        client = api.OwletApiClient(session, environment, email, password)
        try:
            await client.async_login()
        except api.OwletAuthError as err:
            print(f"error: authentication failed: {err}", file=sys.stderr)
            return 1
        except api.OwletApiError as err:
            print(f"error: could not reach Firebase: {err}", file=sys.stderr)
            return 1

        summary["uid"] = client.uid
        if not args.json:
            print(f"Signed in: {email} (uid={client.uid}, region={args.region})")

        try:
            account = await client.async_get_account()
        except api.OwletAccountNotFoundError as err:
            print(f"error: {err}", file=sys.stderr)
            return 1
        except api.OwletApiError as err:
            print(f"error: account request failed: {err}", file=sys.stderr)
            return 1

        profiles = await client.async_get_profiles()
        services = await client.async_get_services()
        devices = await client.async_get_devices()
        dump.update(
            {
                "account": account,
                "profiles": profiles,
                "services": services,
                "devices": devices,
            }
        )
        summary["services"] = [
            {
                "serviceType": s.get("serviceType"),
                "displayName": s.get("displayName"),
                "name": s.get("name"),
                "profiles": s.get("profiles"),
                "device": s.get("device"),
            }
            for s in services
        ]

        if not args.json:
            print(f"Account record: {len(account)} field(s) | profiles: {len(profiles)} | services: {len(services)}")

        for profile in profiles:
            profile_id = extract.profile_id(profile)
            if not profile_id:
                continue
            raw: dict[str, Any] = {}
            try:
                insights = await client.async_get_insights(
                    profile_id,
                    time_zone=timezone_name,
                    start_date=today - timedelta(days=7),
                    end_date=today,
                    temperature_unit=temperature_unit,
                )
            except api.OwletApiError as err:
                print(f"warning: insights for {profile_id}: {err}", file=sys.stderr)
                insights = None
            try:
                window = await client.async_get_sleep_window(profile_id)
            except api.OwletApiError as err:
                print(f"warning: sleep window for {profile_id}: {err}", file=sys.stderr)
                window = None
            try:
                sessions = await client.async_get_sleep_sessions(
                    profile_id,
                    time_zone=timezone_name,
                    start_date=today - timedelta(days=2),
                    end_date=today,
                )
            except api.OwletApiError as err:
                print(f"warning: sleep sessions for {profile_id}: {err}", file=sys.stderr)
                sessions = None

            metrics, groups = extract.extract_cloud_profile(insights, window, sessions)

            clips_raw: Any = None
            clips: list[Any] = []
            if not getattr(args, "no_clips", False):
                try:
                    clips_raw = await client.async_get_clips(
                        profile_id,
                        time_zone=timezone_name,
                        start_date=today - timedelta(days=const.CLIP_LOOKBACK_DAYS - 1),
                        end_date=today + timedelta(days=1),
                    )
                except api.OwletApiError as err:
                    print(
                        f"warning: clips for {profile_id}: {err}; trying the account clip list",
                        file=sys.stderr,
                    )
                    try:
                        account_clips = await client.async_get_account_clips()
                        clips_raw = [
                            clip
                            for clip in account_clips
                            if not isinstance(clip.get("profile"), str)
                            or not clip.get("profile")
                            or (extract.resource_id(clip.get("profile"), "profiles") or clip.get("profile"))
                            == profile_id
                        ]
                    except api.OwletApiError as err2:
                        print(f"warning: clips for {profile_id}: {err2}", file=sys.stderr)
                        clips_raw = None
                if clips_raw is not None:
                    clips = extract.parse_clips(clips_raw)
                    groups.add("clips")
                    metrics.update(extract.extract_clip_metrics(clips))
                    raw["clips"] = clips_raw

            profile_name = extract.profile_name(profile)
            summary["profiles"][profile_id] = {
                "name": profile_name,
                "profileType": profile.get("profileType"),
                "groups": sorted(groups),
                "metrics": metrics,
                "clip_count": len(clips),
            }
            raw["insights"] = insights
            raw["sleep_window"] = window
            raw["sleep_sessions"] = sessions
            dump["profile"][profile_id] = raw

            if not args.json:
                print(f"\nProfile: {profile_name} ({profile_id}) type={profile.get('profileType')}")
                if clips:
                    latest = clips[-1]
                    print(
                        f"  latest clip: {latest.start.isoformat()} "
                        f"({latest.event_label or 'unknown event'}) stream={latest.stream}"
                    )
                if metrics:
                    for key in sorted(metrics):
                        print(f"  {key}: {metrics[key]}")
                else:
                    print("  (no cloud metrics extracted)")

        if not args.no_ayla:
            ayla_client = ayla.OwletAylaClient(
                session, environment, client.async_get_id_token
            )
            try:
                ayla_devices = await ayla_client.async_get_devices()
            except ayla.OwletAylaError as err:
                print(f"warning: Ayla request failed: {err}", file=sys.stderr)
                ayla_devices = None
            if ayla_devices is not None:
                dump["ayla_devices"] = ayla_devices
                dump["ayla_vitals"] = {}
                for device in ayla_devices:
                    dsn = device.get("dsn")
                    if not isinstance(dsn, str) or not dsn:
                        continue
                    entry: dict[str, Any] = {
                        "oem_model": device.get("oem_model"),
                        "model": device.get("model"),
                        "product_name": device.get("product_name"),
                        "sw_version": device.get("sw_version"),
                        "connection_status": device.get("connection_status"),
                    }
                    try:
                        props = await ayla_client.async_get_properties(dsn)
                    except ayla.OwletAylaError as err:
                        entry["error"] = str(err)
                        props = {}
                    vitals, version = extract.vitals_from_properties(props)
                    prop = props.get("REAL_TIME_VITALS")
                    raw_value = prop.get("value") if isinstance(prop, dict) else None
                    dump["ayla_vitals"][dsn] = {
                        "properties": props,
                        "real_time_vitals": raw_value,
                    }
                    entry["vitals"] = extract.live_metrics(vitals)
                    entry["sock_version"] = version
                    summary["ayla"][dsn] = entry
                    if not args.json:
                        print(
                            f"\nAyla device {dsn}: "
                            f"{entry.get('product_name') or entry.get('oem_model') or entry.get('model')} "
                            f"[{entry.get('connection_status')}] sw={entry.get('sw_version')}"
                        )
                        if vitals:
                            for key in sorted(vitals):
                                print(f"  {key}: {vitals[key]}")
                        elif entry.get("error"):
                            print(f"  error: {entry['error']}")
                        else:
                            print("  (no REAL_TIME_VITALS property value)")

    if args.dump:
        with open(args.dump, "w", encoding="utf-8") as fh:
            json.dump(dump, fh, indent=2, default=_json_default)
        if not args.json:
            print(f"\nRaw payload written to {args.dump} (contains personal data!)")

    if args.json:
        print(json.dumps(summary, indent=2, default=_json_default))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Probe the Owlet cloud APIs used by the Home Assistant integration.")
    parser.add_argument("--email", help="Owlet account email (or env OWLET_EMAIL)")
    parser.add_argument("--password", help="Owlet account password (or env OWLET_PASSWORD)")
    parser.add_argument(
        "--region",
        default="prod",
        choices=["prod", "eu", "staging", "dev"],
        help="Owlet region (default: prod)",
    )
    parser.add_argument("--no-ayla", action="store_true", help="Skip Ayla live sock telemetry")
    parser.add_argument("--no-clips", action="store_true", help="Skip the recorded camera clips list / Kinesis references")
    parser.add_argument("--timezone", help="IANA timezone to send to the API (default: local TZ)")
    parser.add_argument("--temperature-unit", default="F", choices=["F", "C", "f", "c"])
    parser.add_argument("--dump", help="Write raw API payloads to this JSON file")
    parser.add_argument("--json", action="store_true", help="Print a JSON summary only")
    args = parser.parse_args(argv)
    try:
        return asyncio.run(_async_run(args))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
