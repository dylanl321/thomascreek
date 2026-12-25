"""Plain names for smart home devices, suggested by the hub and approved by a grown-up in one batch.

Home Assistant names many devices after their model or serial number ("NTZ100487Q Lower Oven", "VV142830 Fridge
Ice Boost"). Dylan asked (Dec 23 2026 AI pick list, idea 5) for the AI to suggest plain names ("Lower oven") that he
approves in one go.

- **Which names.** Only names with junk in them: a model or serial code (a word of 5+ characters mixing letters
  and digits, or the device's model), underscores, an entity id, a maker's name repeated, shouting capitals, or no
  name at all. A name that is only differently capitalised is left alone, and so is a room name in a device name
  (Home Assistant's voice and other apps rely on it).
- **The rules** (shared with the Wi-Fi device names in hub/netdevices.py, which differ only in allowing a person's
  name and 32 characters): sentence case, no model numbers or serials, no maker unless it's the only word, at most
  24 characters, never a person's name unless the current name has it.
- **Who suggests.** `clean()` first, deterministic. Names it can't make plain enough (or that need knowing what a
  device is) go to the model once, through the brain router under the AI page feature `device_names`; its answer
  is checked against the rules and `clean()` is the fallback.
- **Approving.** `accept(ids, names)` writes each name into Home Assistant's registry (the entity's name, or the
  device's `name_by_user` for an appliance card), so every screen, Home Assistant itself and the Wi-Fi list (which
  takes Home Assistant's name by MAC) use it. Each change is kept for `undo`. Nothing changes without a grown-up's
  approval.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from typing import TYPE_CHECKING, Any

from . import aiusage

if TYPE_CHECKING:
    from .state import Hub

log = logging.getLogger("hub.devnames")

FEATURE = aiusage.register("device_names", "Plain device names",
                           "Suggests plain names for smart home devices named after a model number; a grown-up "
                           "approves them.", area="house")
KV_PENDING = "devices.tidy"          # {id: {current, suggested, why, source, at, key}}
KV_DONE = "devices.tidy_done"        # {id: {old, new, shown_before, at, by}}
KV_DISMISSED = "devices.tidy_dismissed"  # {id: name it was dismissed for}
KV_AI = "devices.tidy_ai"            # {at, used, error}: the last time the model was asked, for the admin's view
KIND_WORDS = {"light": "Light", "switch": "Switch", "fan": "Fan", "climate": "Thermostat", "media": "Player",
              "speaker": "Speaker", "lock": "Lock", "garage": "Garage door", "vacuum": "Vacuum", "oven": "Oven",
              "sensor": "Sensor", "camera": "Camera", "valve": "Valve", "select": "Setting"}


def has_word(name: str) -> bool:
    """A name says what a thing is when it keeps at least one real word (3+ letters, not a code)."""
    return any(len(w) >= 3 and w.isalpha() for w in re.split(r"[\s\-']+", name or ""))


def once(name: str) -> str:
    """"Large Garage Door Garage Door" is the Large Garage Door: Home Assistant puts a device's name before its
    entity's, and both may end alike. One word said twice may be a real name and stays."""
    return _TWICE.sub(r"\1", name)


_TWICE = re.compile(r"\b(\w+(?: \w+)+) \1$", re.I)
MAX_LEN = 24
AI_BATCH = 40
AI_UNASKED_S = 30 * 60  # a row the AI never answered for (its call failed) is tried again after this
AI_RETRY_S = 6 * 3600  # names the rules made are offered to the model again this often (it may have been off)

_CODE = re.compile(r"^(?=.*[A-Za-z])(?=.*\d)[A-Za-z0-9\-]{5,}$")
_HEX = re.compile(r"^(?:[0-9a-fA-F]{2}[:\-]?){4,}$|^[0-9a-fA-F]{8,}$")
_ACRONYM = re.compile(r"^[A-Z0-9]{2,4}$")
SPECIAL = {"ipad": "iPad", "iphone": "iPhone", "tv": "TV", "led": "LED", "hvac": "HVAC", "ac": "AC", "usb": "USB",
           "hdmi": "HDMI", "wifi": "Wi-Fi", "wled": "WLED", "lg": "LG", "ge": "GE", "imac": "iMac",
           "macbook": "MacBook", "homepod": "HomePod", "ecobee": "ecobee"}
BRANDS = {"apple", "sonos", "roku", "shield", "hue", "nest", "xbox", "playstation", "google", "samsung", "roborock",
          "frigate", "plex", "kindle", "alexa", "chromecast", "bambu", "tesla", "govee", "dyson"}
SMALL = {"and", "of", "the", "a", "to", "in", "on"}
SYSTEM = (
    "You name smart home devices for a family's home app. Each item has its current Home Assistant name, its room, "
    "what kind of device it is, its maker and model, and a mechanical clean-up. Give each a short plain name a "
    "family member would say out loud. Rules: sentence case (only the first word and proper nouns capitalised); "
    "no model numbers, serial numbers or codes; leave out the maker unless it is the only way to tell what it is; "
    f"at most {MAX_LEN} characters; never add a person's name the current name doesn't have; keep a room or place "
    "word that is already in the name; don't invent what a device is: when unsure, give the mechanical clean-up. "
    "`why` is a few plain words saying what changed. Answer JSON only."
)
# Strict structured output: every object closes its properties and lists them all as required.
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["names"], "properties": {
    "names": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["id", "name", "why"],
        "properties": {"id": {"type": "string"}, "name": {"type": "string"}, "why": {"type": "string"}}}}}}


def _is_code(tok: str, model: str | None = None) -> bool:
    t = tok.strip("()[],")
    if not t:
        return False
    if model and t.lower() == model.lower():
        return True
    return bool(_CODE.match(t) or _HEX.match(t))


def _case(words: list[str]) -> str:
    out = []
    for i, w in enumerate(words):
        low = w.lower()
        if low in SPECIAL:
            out.append(SPECIAL[low])
        elif low in BRANDS:
            out.append(low.capitalize())
        elif _ACRONYM.match(w) and not w.isdigit():
            out.append(w)  # TV, S8, AC
        elif w.endswith(("'s", "’s")) and w[:1].isupper():
            out.append(w)  # a person's name stays as it was
        elif i == 0:
            out.append(w[:1].upper() + w[1:].lower())
        else:
            out.append(low)
    return " ".join(out)


def clean(name: str | None, *, manufacturer: str | None = None, model: str | None = None, cut: bool = True) -> str:
    """The mechanical plain name: codes, underscores, repeated words and the maker out; sentence case."""
    raw = (name or "").strip()
    if "." in raw and " " not in raw:  # an entity id
        raw = raw.split(".", 1)[1]
    if raw.isupper():
        raw = raw.lower()
    words = [w for w in re.split(r"[\s_]+", raw) if w]
    maker = {m.lower() for m in re.split(r"[\s_]+", manufacturer or "") if len(m) > 1}
    kept: list[str] = []
    for w in words:
        if _is_code(w, model):
            continue
        if w.lower() in maker and len(words) > 1:
            continue
        if kept and kept[-1].lower() == w.lower():
            continue
        kept.append(w)
    while kept and kept[-1].lower() in SMALL:
        kept.pop()
    if not kept:
        return ""
    text = _case(kept)
    if cut and len(text) > MAX_LEN + 8:  # long names keep their first words; a person can edit before approving
        short = text[:MAX_LEN + 8].rsplit(" ", 1)[0]
        text = short or text[:MAX_LEN + 8]
    return text


def needs_tidy(name: str | None, *, manufacturer: str | None = None, model: str | None = None) -> bool:
    """True when the name has junk in it, not just a different capitalisation."""
    raw = (name or "").strip()
    if not raw:
        return True
    if "_" in raw or ("." in raw and " " not in raw):
        return True
    words = raw.split()
    if any(_is_code(w, model) for w in words):
        return True
    low = [w.lower() for w in words]
    if any(low[i] == low[i + 1] for i in range(len(low) - 1)):
        return True
    return any(w.isupper() and len(w) > 4 and w.isalpha() for w in words)


def rules_why(name: str, *, model: str | None = None) -> str:
    """What the rules changed, in a few words."""
    raw = (name or "").strip()
    words = raw.split()
    if not raw:
        return "It had no name"
    if any(_is_code(w, model) for w in re.split(r"[\s_]+", raw)):
        return "Model number taken out"
    low = [w.lower() for w in words]
    if any(low[i] == low[i + 1] for i in range(len(low) - 1)):
        return "Repeated word taken out"
    if "_" in raw or ("." in raw and " " not in raw):
        return "Underscores taken out"
    return "Capitals evened out"


def acceptable(name: str, current: str) -> bool:
    """A suggestion keeps the rules: short, no codes, not empty, and no new capitalised word that looks like a
    person's name the current one doesn't have."""
    n = " ".join((name or "").split())
    if not n or len(n) > MAX_LEN + 8 or any(_is_code(w) for w in n.split()):
        return False
    cur = {w.lower() for w in current.replace("’", "'").split()}
    for w in n.replace("’", "'").split():
        if w.lower().endswith("'s") and w.lower() not in cur:
            return False
    return True


class DeviceNames:
    def __init__(self, hub: "Hub"):
        self.hub = hub
        self._ai_at = 0.0

    # -- store ----------------------------------------------------------------------------------
    def _kv(self, key: str) -> dict[str, Any]:
        raw = self.hub.db.kv_get(key) or {}
        return dict(raw) if isinstance(raw, dict) else {}

    def pending(self) -> list[dict[str, Any]]:
        rows = self._kv(KV_PENDING)
        return [{"id": k, **{f: v.get(f) for f in ("current", "suggested", "why", "source", "room", "kind")}}
                for k, v in sorted(rows.items(), key=lambda kv: (kv[1].get("room") or "", kv[1].get("current") or ""))]

    def done(self) -> list[dict[str, Any]]:
        return [{"id": k, "old": v.get("shown_before"), "new": v.get("new"), "at": v.get("at")}
                for k, v in sorted(self._kv(KV_DONE).items(), key=lambda kv: -(kv[1].get("at") or 0))]

    def renamed(self) -> dict[str, str]:
        """Shown-before name -> approved name, for tidying words in cards made from older names."""
        return {v["shown_before"]: v["new"] for v in self._kv(KV_DONE).values()
                if v.get("shown_before") and v.get("new") and len(v["shown_before"]) >= 4}

    # -- candidates -----------------------------------------------------------------------------
    def candidates(self) -> dict[str, dict[str, Any]]:
        """Every device a person can see whose name has junk in it: {id: facts}."""
        from .home import kind_for

        home = self.hub.home
        out: dict[str, dict[str, Any]] = {}
        for eid, st in list(home.states.items()):
            area = home.entity_area.get(eid)
            if not area or not home.listed(eid):
                continue
            kind = kind_for(st)
            if kind is None or kind == "garage_lock":
                continue
            name = (st.get("attributes") or {}).get("friendly_name") or ""
            dev = home.ha_devices.get(home.entity_device.get(eid, "")) or {}
            if not needs_tidy(name, manufacturer=dev.get("manufacturer"), model=dev.get("model")):
                continue
            out[eid] = {"current": name, "room": (home.areas.get(area) or {}).get("name"), "kind": kind,
                        "maker": dev.get("manufacturer"), "model": dev.get("model"),
                        "cleaned": clean(name, manufacturer=dev.get("manufacturer"), model=dev.get("model"))}
        for card in home.appliances() if home.ha_devices else []:
            key = str(card.get("id") or "")
            if not key.startswith("device:"):
                continue
            dev = home.ha_devices.get(key.split(":", 1)[1]) or {}
            name = dev.get("name") or card.get("name") or ""
            if not needs_tidy(name, manufacturer=dev.get("manufacturer"), model=dev.get("model")):
                continue
            room = (home.areas.get(card.get("room_id") or "") or {}).get("name")
            out[key] = {"current": name, "room": room, "kind": card.get("type") or "appliance",
                        "maker": dev.get("manufacturer"), "model": dev.get("model"),
                        "cleaned": clean(name, manufacturer=dev.get("manufacturer"), model=dev.get("model"))}
        return out

    @staticmethod
    def _key(facts: dict[str, Any]) -> str:
        return hashlib.sha1(json.dumps([facts.get("current"), facts.get("room"), facts.get("model")],
                                       default=str).encode()).hexdigest()[:12]

    async def refresh(self, use_ai: bool = True, force: bool = False) -> list[dict[str, Any]]:
        """Bring the pending list up to date: new junk names get a suggestion, fixed or gone ones drop off.

        A rules-only row goes back to the AI when the AI never answered for it (the call failed or it came
        before the AI was reachable) once AI_UNASKED_S has passed, every AI_RETRY_S otherwise, and at once on
        `force` (a person pulled to refresh)."""
        cands = self.candidates()
        pending = self._kv(KV_PENDING)
        dismissed = self._kv(KV_DISMISSED)
        keep: dict[str, Any] = {}
        todo: dict[str, dict[str, Any]] = {}
        last_ai = self.hub.db.kv_get(KV_AI) or {}
        since_ai = time.time() - float((last_ai or {}).get("at") or 0)
        retry_asked = use_ai and (force or since_ai >= AI_RETRY_S)
        retry_unasked = use_ai and (force or since_ai >= AI_UNASKED_S)
        for k, f in cands.items():
            if dismissed.get(k) == f["current"]:
                continue
            old = pending.get(k)
            retry = old and old.get("source") == "rules" and (retry_asked if old.get("asked") else retry_unasked)
            if old and old.get("key") == self._key(f) and not retry:
                if old.get("source") == "rules":  # rows saved by an older build carry an older "why"
                    old = {**old, "why": rules_why(f["current"], model=f["model"])}
                keep[k] = old
            else:
                todo[k] = f
        if todo:
            words = await self._suggest(todo) if use_ai else None
            asked = set(list(todo)[:AI_BATCH]) if words is not None else set()
            words = words or {}
            for k, f in todo.items():
                name, why, source = f["cleaned"], rules_why(f["current"], model=f["model"]), "rules"
                got = words.get(k)
                if got and acceptable(got[0], f["current"]) and has_word(got[0]):
                    name, why, source = " ".join(got[0].split()), got[1] or why, "ai"
                if name and not has_word(name):  # "546a" says nothing: "Light 546a"
                    name = f"{KIND_WORDS.get(f['kind'] or '', 'Device')} {name}"
                if not name or name == f["current"]:
                    continue
                keep[k] = {"current": f["current"], "suggested": name, "why": why, "source": source,
                           "room": f["room"], "kind": f["kind"], "key": self._key(f), "at": time.time(),
                           "asked": k in asked}
        if keep != pending:
            self.hub.db.kv_set(KV_PENDING, keep)
        return self.pending()

    async def _suggest(self, todo: dict[str, dict[str, Any]]) -> dict[str, tuple[str, str]] | None:
        """The AI's names by id; None when the AI did not answer (no router, a failed call or an error)."""
        brain = getattr(self.hub, "brain", None)
        router = getattr(brain, "router", None)
        if router is None:
            return None
        items = [{"id": k, "name": f["current"], "room": f["room"], "kind": f["kind"], "maker": f["maker"],
                  "model": f["model"], "clean_up": f["cleaned"]} for k, f in list(todo.items())[:AI_BATCH]]
        try:
            t = await router.think(system=SYSTEM, payload={"devices": items}, schema=SCHEMA, tier="cheap",
                                   escalate=False, max_tokens=1500, feature=FEATURE.id, trigger="device_names")
        except Exception as exc:  # noqa: BLE001 - the rules' names stand
            log.info("device name suggestions failed: %s", type(exc).__name__)
            self.hub.db.kv_set(KV_AI, {"at": time.time(), "used": False, "error": type(exc).__name__})
            return None
        data = t.data if isinstance(t.data, dict) else {}
        err = getattr(t, "error", None)
        if err:
            log.info("device name suggestions fell back to the rules: %s", err)
        self.hub.db.kv_set(KV_AI, {"at": time.time(), "used": bool(data.get("names")), "error": err})
        if err:
            return None
        out: dict[str, tuple[str, str]] = {}
        for row in data.get("names") or []:
            if isinstance(row, dict) and row.get("id") in todo and isinstance(row.get("name"), str):
                out[row["id"]] = (row["name"], str(row.get("why") or "")[:80])
        return out

    # -- approving ------------------------------------------------------------------------------
    async def _write(self, key: str, name: str | None) -> None:
        ws = self.hub.ha_ws
        if key.startswith("device:"):
            await ws.request({"type": "config/device_registry/update", "device_id": key.split(":", 1)[1],
                              "name_by_user": name}, timeout=15)
        else:
            await ws.request({"type": "config/entity_registry/update", "entity_id": key, "name": name}, timeout=15)

    async def accept(self, ids: list[str], names: dict[str, str] | None, by: str | None) -> dict[str, Any]:
        pending = self._kv(KV_PENDING)
        done = self._kv(KV_DONE)
        names = names or {}
        renamed, failed = [], []
        for k in ids:
            row = pending.get(k)
            if row is None:
                failed.append({"id": k, "reason": "Not on the list any more"})
                continue
            new = " ".join(str(names.get(k) or row["suggested"]).split())[:40]
            if not new:
                failed.append({"id": k, "reason": "Empty name"})
                continue
            old = None
            if not k.startswith("device:"):
                old = (self.hub.home.entity_meta.get(k) or {}).get("name")
            try:
                await self._write(k, new)
            except Exception as exc:  # noqa: BLE001
                failed.append({"id": k, "reason": f"Home Assistant said no: {str(exc)[:80]}"})
                continue
            done[k] = {"old": old, "new": new, "shown_before": row["current"], "at": time.time(), "by": by}
            pending.pop(k, None)
            renamed.append(k)
            if k in self.hub.home.entity_meta:
                self.hub.home.entity_meta[k]["name"] = new
        self.hub.db.kv_set(KV_PENDING, pending)
        self.hub.db.kv_set(KV_DONE, done)
        if renamed:
            self.hub.db.log("devices.rename", "ok", person_id=by, target="devices",
                            params={"ids": renamed[:50], "count": len(renamed)})
            self.hub.home.areas_at = 0.0  # re-read the registry for the device names on the next refresh
        return {"renamed": renamed, "failed": failed}

    def dismiss(self, ids: list[str]) -> int:
        pending = self._kv(KV_PENDING)
        dismissed = self._kv(KV_DISMISSED)
        n = 0
        for k in ids:
            row = pending.pop(k, None)
            if row:
                dismissed[k] = row["current"]
                n += 1
        self.hub.db.kv_set(KV_PENDING, pending)
        self.hub.db.kv_set(KV_DISMISSED, dict(list(dismissed.items())[-2000:]))
        return n

    async def undo(self, ids: list[str] | None, by: str | None) -> dict[str, Any]:
        done = self._kv(KV_DONE)
        targets = list(done) if ids is None else [k for k in ids if k in done]
        undone, failed = [], []
        for k in targets:
            try:
                await self._write(k, done[k].get("old"))
            except Exception as exc:  # noqa: BLE001
                failed.append({"id": k, "reason": f"Home Assistant said no: {str(exc)[:80]}"})
                continue
            done.pop(k)
            undone.append(k)
        self.hub.db.kv_set(KV_DONE, done)
        if undone:
            self.hub.db.log("devices.rename_undo", "ok", person_id=by, target="devices",
                            params={"ids": undone[:50], "count": len(undone)})
            self.hub.home.areas_at = 0.0
        return {"undone": undone, "failed": failed}
