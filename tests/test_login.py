"""The app login (login2 + emailed code), against a fake Ecovacs API."""
import base64, json, logging
from unittest.mock import patch
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from deebot_client import exceptions as ex
from deebot_client.authentication import create_rest_config
from custom_components.ecovacs_t90s.const import DOMAIN
from custom_components.ecovacs_t90s import login as L

KEY = rsa.generate_private_key(public_exponent=65537, key_size=1024)
DER = base64.b64encode(KEY.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).decode()
PW = "p@ss+word/="
OK = {"code": "0000", "data": {"uid": "u", "accessToken": "at", "loginResult": "SUCCESS"}}
RISK = {"code": "0000", "data": {"loginResult": "HIGH_RISK", "loginRiskScene": "NEW_DEVICE", "riskTicket": "SECRET-TICKET"}}

def dec(v): return KEY.decrypt(base64.b64decode(v), padding.PKCS1v15()).decode()

class Resp:
    headers = {"content-type": "text/plain"}
    status = 200
    def __init__(s, d): s.d = d
    async def __aenter__(s): return s
    async def __aexit__(s, *a): return False
    def raise_for_status(s): pass
    async def json(s, **k): return s.d

class Api:
    def __init__(s):
        s.calls = []
        s.r = {"getConfig": {"code": "0000", "data": [{"key": "PUBLIC.KEY.CONFIG", "value": json.dumps({"publicKey": DER})}]},
               "login2": RISK, "sendEmailVerifyCode": {"code": "0000", "data": {"verifyId": "SECRET-VID"}},
               "loginByRiskVerify": OK, "login": OK, "getAuthCode": {"code": "0000", "data": {"authCode": "ac"}}}
    def get(s, url, params=None, **k):
        s.calls.append((url, dict(params))); return Resp(s.r[url.rsplit("/", 1)[1]])
    def post(s, url, **k):
        s.calls.append((url, k.get("json"))); return Resp({"result": "ok", "userId": "u", "token": "tok", "last": 604800000})
    def of(s, n): return [c for c in s.calls if c[0].endswith("/" + n)]

def make(api, self_hosted=False, country="US"):
    return L.create_authenticator(create_rest_config(api, device_id="DEV", alpha_2_country=country), "me@example.com", PW, self_hosted=self_hosted)

async def test_full_flow_and_logs(caplog):
    caplog.set_level(logging.DEBUG)
    api = Api(); a = make(api)
    with pytest.raises(ex.DeviceVerificationRequiredError): await a.authenticate()
    url, q = api.of("login2")[0]
    assert "/v2/private/us/EN/DEV/global_e/3.16.1/" in url
    assert dec(q["encryptAccount"]) == "me@example.com" and dec(q["encryptPwd"]) == PW
    await a.request_device_verification_code()
    url, q = api.of("sendEmailVerifyCode")[0]
    assert "/v1/private/" in url and q["verifyType"] == "EMAIL_LOGIN_RISK_CHECK"
    api.r["loginByRiskVerify"] = {"code": "1012", "msg": "wrong"}
    with pytest.raises(ex.InvalidVerificationCodeError): await a.verify_device("0")
    api.r["loginByRiskVerify"] = OK
    c = await a.verify_device(" 123456 ")
    url, q = api.of("loginByRiskVerify")[1]
    assert "/v2/" in url and q["verifyCode"] == "123456" and q["riskTicket"] == "SECRET-TICKET" and q["verifyId"] == "SECRET-VID"
    assert c.token == "tok" and a.account_credentials.access_token == "at"
    # Renewal needs neither the password nor a new code
    await a.authenticate(force=True); assert len(api.of("login2")) == 1
    for s in ("SECRET-TICKET", "SECRET-VID", PW): assert s not in caplog.text
    await a.teardown()

@pytest.mark.parametrize("r", [{"code": "10102", "msg": "Incorrect password"}, {"code": "1005", "msg": "x"}, {"code": "0000", "data": {"loginResult": "PASSWORD_ERROR"}}])
async def test_wrong_password(r):
    api = Api(); api.r["login2"] = r; a = make(api)
    with pytest.raises(ex.InvalidAuthenticationError): await a.authenticate()
    await a.teardown()

async def test_other_result_rejected():
    api = Api(); api.r["login2"] = {"code": "0000", "data": {"loginResult": "MEDIUM_RISK"}}; a = make(api)
    with pytest.raises(ex.AuthenticationError, match="MEDIUM_RISK"): await a.authenticate()
    await a.teardown()

async def test_trusted_device_needs_no_code():
    api = Api(); api.r["login2"] = OK; a = make(api)
    assert (await a.authenticate()).token == "tok"; await a.teardown()

async def test_self_hosted_keeps_old_login():
    api = Api(); a = make(api, self_hosted=True)
    await a.authenticate(); assert api.of("login") and not api.of("login2"); await a.teardown()

async def test_config_flow(hass):
    """Password form, then code form, then the entry."""
    api = Api(); base = "custom_components.ecovacs_t90s."
    async def ok(*a): return {}
    with (patch(base + "config_flow.aiohttp_client.async_get_clientsession", return_value=api),
          patch(base + "config_flow._validate_mqtt", ok), patch(base + "async_setup_entry", return_value=True)):
        f = hass.config_entries.flow
        r = await f.async_init(DOMAIN, context={"source": "user"})
        r = await f.async_configure(r["flow_id"], {"mode": "cloud"})
        r = await f.async_configure(r["flow_id"], {"username": "me@example.com", "password": PW, "country": "US"})
        assert r["step_id"] == "device_verification", r
        r = await f.async_configure(r["flow_id"], {"verification_code": "123456"})
        assert r["type"] == "create_entry", r
        assert r["data"]["account_credentials"]["access_token"] == "at"
        await hass.async_block_till_done()
