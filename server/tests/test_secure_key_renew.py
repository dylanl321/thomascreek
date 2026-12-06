"""A phone renews its Face ID key after iOS destroyed the old one (Face ID changed): POST /v1/devices/me/secure-key."""

from __future__ import annotations

import base64
import json

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from hub.crypto import confirm_message

from .conftest import Phone


def _renew(client, phone: Phone, new_key: ec.EllipticCurvePrivateKey, sign_with=None):
    raw = json.dumps({"secure_public_key": Phone.pub(new_key)}).encode()
    hdr = {**phone.h, "Content-Type": "application/json"}
    r = client.post("/v1/devices/me/secure-key", content=raw, headers=hdr)
    if r.status_code != 428:
        return r
    nonce = r.json()["nonce"]
    sig = (sign_with or new_key).sign(confirm_message(nonce, raw), ec.ECDSA(hashes.SHA256()))
    return client.post("/v1/devices/me/secure-key", content=raw,
                       headers={**hdr, "X-TC-Confirm": f"{nonce}.{base64.b64encode(sig).decode()}"})


def test_renew_at_home_replaces_the_key_and_confirm_works_again(hub, home_client, people):
    dylan = people["phones"]["Dylan"]
    old = dylan.secure
    new = ec.generate_private_key(ec.SECP256R1())
    r = _renew(home_client, dylan, new)
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "changed": True}
    assert hub.db.device(dylan.device_id)["secure_public_key"] == Phone.pub(new)
    assert hub.db.one("SELECT COUNT(*) AS n FROM activity WHERE action='device.secure_key'")["n"] == 1
    # The old key no longer confirms; the new one does.
    dylan.secure = old
    assert dylan.secure_post("/v1/devices/join", {"person_id": people["avery"]["id"]}).status_code == 428
    dylan.secure = new
    assert dylan.secure_post("/v1/devices/join", {"person_id": people["avery"]["id"]}).status_code != 428


def test_renew_needs_a_signature_from_the_new_key(hub, home_client, people):
    dylan = people["phones"]["Dylan"]
    before = hub.db.device(dylan.device_id)["secure_public_key"]
    new = ec.generate_private_key(ec.SECP256R1())
    other = ec.generate_private_key(ec.SECP256R1())
    r = _renew(home_client, dylan, new, sign_with=other)
    assert r.status_code == 428
    assert hub.db.device(dylan.device_id)["secure_public_key"] == before


def test_renew_is_refused_away_from_home(hub, away_client, people):
    dylan = people["phones"]["Dylan"]
    dylan.client = away_client
    before = hub.db.device(dylan.device_id)["secure_public_key"]
    r = _renew(away_client, dylan, ec.generate_private_key(ec.SECP256R1()))
    assert r.status_code == 403
    assert r.json()["error"] == "not_home"
    assert hub.db.device(dylan.device_id)["secure_public_key"] == before


def test_a_pending_phone_cannot_renew(hub, home_client):
    ph = Phone(home_client, "Someone's iPhone")
    ph.enroll()
    ph.sign_in()
    r = _renew(home_client, ph, ec.generate_private_key(ec.SECP256R1()))
    assert r.status_code == 403
