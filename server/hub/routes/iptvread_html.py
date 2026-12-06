"""The "Lists and guide" card of the hub web page: every provider's last read, a Refresh now button for each and for
all, and the steps of a read that is running, followed live (Dec 6 2026).

Drawn from the read progress (hub/catalogread.py) and the address checks (hub/iptvaddr.py); nothing here reads a
provider list. Counts, step names, times and short reasons; never a login or a password. A provider's address is
shown here as it is on the providers section above it (Dylan typed it there).
"""

from __future__ import annotations

import html
from typing import Any

from .. import catalogread, iptvplay
from .admin_health import ago

POLL_MS = 2500

_STEP_MARK = {"ok": "✓", "failed": "✗", "reading": "…"}


def _n(value: Any) -> str:
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return "?"


def _counts_line(counts: dict[str, Any]) -> str:
    bits = [f"{_n(counts[k])} {k}" for k in ("channels", "films", "series") if counts.get(k) is not None]
    if counts.get("guide"):
        bits.append(f"guide for {_n(counts['guide'])} channels")
    return ", ".join(bits)


def _steps_html(rec: dict[str, Any], main: bool) -> str:
    steps = rec.get("steps") or {}
    names = catalogread.STEPS_MAIN if main else catalogread.STEPS_OTHER
    out = []
    for name in names:
        s = steps.get(name)
        word = catalogread.STEP_WORDS[name]
        if not s:
            out.append(f"<span class=dim>{word}</span>")
            continue
        n = f" {_n(s['n'])}" if s.get("n") is not None and name != "saving" else ""
        mark = _STEP_MARK.get(s.get("state"), "")
        cls = {"ok": "pill-ok", "failed": "pill-miss", "reading": "pill-warn"}.get(s.get("state"), "dim")
        why = f" title='{html.escape(str(s['why']))}'" if s.get("why") else ""
        out.append(f"<span class={cls}{why}>{mark} {word}{n}</span>")
    return " ".join(out)


def _address_line(p: dict[str, Any]) -> str:
    e = html.escape
    rows = p.get("addresses") or []
    down = [a for a in rows if a.get("state") == "down"]
    if not rows:
        return ""
    if not down:
        if all(a.get("state") == "ok" for a in rows):
            return "<span class=dim>Address answering</span>" if len(rows) == 1 else \
                f"<span class=dim>All {len(rows)} addresses answering</span>"
        return "<span class=dim>Address not checked yet</span>"
    if len(down) == len(rows):
        a = down[0]
        what = "The address" if len(rows) == 1 else "No address"
        verb = "isn't answering" if len(rows) == 1 else "is answering"
        return (f"<span class=pill-miss>{what} {verb}</span> <span class=dim>{e(str(a.get('why') or ''))}"
                f" · since {ago(a.get('since'))}</span>")
    using = next((a for a in rows if a.get("in_use")), None)
    return (f"<span class=pill-warn>{len(down)} of {len(rows)} addresses down</span> <span class=dim>using "
            f"{'the main address' if using and using.get('main') else 'a backup'}</span>")


def _state_pill(rec: dict[str, Any], fallback_problem: str | None) -> str:
    state = rec.get("state")
    if state == "reading":
        word = catalogread.STEP_WORDS.get(str(rec.get("step") or ""), "Starting").lower()
        return f"<span class=pill-warn>Reading {html.escape(word)}…</span>"
    if state == "waiting":
        return "<span class=pill-warn>Waiting</span>"
    if state == "failed":
        return "<span class=pill-miss>Last read failed</span>"
    if state == "partly":
        return "<span class=pill-warn>Partly read</span>"
    if state == "done":
        return "<span class=pill-ok>Read</span>"
    if fallback_problem:
        return "<span class=pill-miss>Not read</span>" if "fail" in fallback_problem or "skipped" in fallback_problem \
            else "<span class=pill-warn>Not read yet</span>"
    return "<span class=pill-ok>Read</span>"


def card(h: Any, csrf: str, *, open_: bool = False) -> str:
    """The whole card, wrapped in a div the page refreshes every POLL_MS while a read runs."""
    e = html.escape
    catalog = getattr(h, "tv_catalog", None)
    if catalog is None:
        return ""
    busy = bool(catalog.busy()) if hasattr(catalog, "busy") else False
    progress = catalogread.view(h.db, busy)
    run, recs = progress["run"], progress["providers"]
    running = progress["running"]
    providers = iptvplay.providers(h)
    if not providers:
        return ""
    readable = set(catalog._extra_logins()) if hasattr(catalog, "_extra_logins") else set()
    # Providers read before the progress record existed: their counts and problem from the stored lists.
    fallback: dict[str, dict[str, Any]] = {}
    if any(not (recs.get(p["id"]) or {}).get("last_counts") for p in providers) and hasattr(catalog, "list_status"):
        try:
            fallback = {r["provider"]: r for r in catalog.list_status()}
        except Exception:  # noqa: BLE001 - the card shows "not read yet" instead
            fallback = {}
    hid = f"<input type=hidden name=csrf value={csrf}>"
    off = " disabled" if running else ""
    rows = []
    failing = 0
    for p in providers:
        pid = p["id"]
        rec = dict(recs.get(pid) or {})
        old = fallback.get(pid) or {}
        what = run.get("what")
        in_run = what == "all" or what == pid or (what == "extras" and not p["main"])
        if running and in_run and rec.get("state") != "reading" \
                and float(rec.get("started_at") or 0) < float(run.get("started_at") or 0):
            rec["state"] = "waiting"
        counts = rec.get("last_counts") or ({"channels": old.get("channels"), "films": old.get("films"),
                                              "series": old.get("series")} if old.get("read_at") else {})
        last_ok = rec.get("last_ok") or old.get("read_at")
        problem = rec.get("why") if rec.get("state") in ("failed", "partly") else (None if rec else old.get("problem"))
        if rec.get("state") == "failed" or (not rec and old.get("problem") and "fail" in str(old.get("problem"))):
            failing += 1
        lines = []
        if rec.get("state") in ("reading", "waiting") or rec.get("steps"):
            lines.append(f"<div style='margin-top:4px'>{_steps_html(rec, p['main'])}</div>")
        if counts and any(v is not None for v in counts.values()):
            lines.append(f"<div class=dim>Last good read {ago(last_ok)}: {e(_counts_line(counts))}</div>")
        elif not rec.get("state") == "reading":
            lines.append("<div class=dim>Not read yet</div>")
        if rec.get("finished_at") and rec.get("state") in ("failed", "partly"):
            why = e(str(problem or "no reason noted"))
            lines.append(f"<div class=dim>Tried {ago(rec.get('finished_at'))}: {why}</div>")
        elif problem and not rec:
            lines.append(f"<div class=dim>{e(str(problem))}</div>")
        addr = _address_line(p)
        if addr:
            lines.append(f"<div>{addr}</div>")
        can = p["main"] or pid in readable
        button = (f"<form method=post action=/admin/iptv/read class=inline>{hid}"
                  f"<input type=hidden name=what value='{e(pid)}'>"
                  f"<button class=ghost2{off}>Refresh now</button></form>" if can else
                  "<span class=dim>Add a login to read it</span>")
        tag = " <span class=tag>Main</span>" if p["main"] else ""
        rows.append(f"<div class=row><div style='min-width:0'><b>{e(p['name'])}</b>{tag} "
                    f"{_state_pill(rec, None if rec else old.get('problem'))}{''.join(lines)}</div>"
                    f"<div>{button}</div></div>")
    if running:
        who = "asked on this page" if run.get("why") == "manual" else "automatic"
        head = f"Reading now · started {ago(run.get('started_at'))} ({who})"
        pill = "<span class=pill-warn>Reading…</span>"
    elif run.get("finished_at"):
        state = {"failed": "stopped with a problem", "stopped": "was cut short"}.get(str(run.get("state")), "finished")
        msg = f": {e(str(run['message']))}" if run.get("message") and run.get("state") == "failed" else ""
        head = f"Last read {state} {ago(run.get('finished_at'))}{msg}"
        pill = (f"<span class=pill-miss>{failing} not reading</span>" if failing else
                f"<span class=pill-ok>Read {ago(run.get('finished_at'))}</span>")
    else:
        head = "The hub reads every provider by itself every few hours, and right after one is added or changed."
        pill = (f"<span class=pill-miss>{failing} not reading</span>" if failing
                else "<span class=pill-ok>Automatic</span>")
    all_button = (f"<form method=post action=/admin/iptv/read class=inline>{hid}<input type=hidden name=what value=all>"
                  f"<button{off}>Refresh all now</button></form>")
    opened = " open" if open_ or running else ""
    script = ""
    if running:
        # Follow the read: fetch this card again until it says the read ended. connect-src 'self' allows it.
        script = (f"<script>(function(){{var el=document.getElementById('iptvread');var t=setInterval(function(){{"
                  f"fetch('/admin/iptv/read?open={1 if opened else 0}',{{credentials:'same-origin'}})"
                  f".then(function(r){{"
                  f"if(!r.ok){{clearInterval(t);return null}}return r.text()}}).then(function(x){{if(!x)return;"
                  f"var d=document.createElement('div');d.innerHTML=x;var n=d.querySelector('#iptvread');if(!n)return;"
                  f"var o=el.querySelector('details');n.querySelector('details').open=o?o.open:true;"
                  f"el.innerHTML=n.innerHTML;if(n.getAttribute('data-running')!=='1')clearInterval(t)}})"
                  f".catch(function(){{}})}},{POLL_MS})}})()</script>")
    return (f"<div id=iptvread data-running={1 if running else 0}><details class=key{opened}><summary>"
            f"<span>Lists and guide</span>{pill}</summary><div class=kbody>"
            f"<div class=row><div class=dim>{e(head)}. Refresh reads channels, films, series and "
            f"(for the main provider) "
            f"the guide again; the TVs keep the last lists until it's done.</div><div>{all_button}</div></div>"
            f"{''.join(rows)}</div></details></div>{script}")
