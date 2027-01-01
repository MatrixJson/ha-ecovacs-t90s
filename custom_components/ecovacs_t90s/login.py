"""Login to the Ecovacs cloud the way the current Ecovacs app does.

Ecovacs no longer sends a verification code for the login of deebot-client
(``v1/user/login``): the request ends with ``0003 Parameter error``. The app
uses ``v2/user/login2`` with an encrypted account and password. For a new
device Ecovacs answers with a risk ticket, and the emailed code then completes
the login through ``v2/user/loginByRiskVerify``.

The flow follows DeebotUniverse/client.py pull request 1920 (GPL-3.0). Remove
this module once the installed deebot-client has the flow itself.

Self-hosted servers and accounts in China keep the login of deebot-client.
"""

from __future__ import annotations

from typing import Any, Final, override
from urllib.parse import urljoin

from deebot_client import authentication as deebot_auth
from deebot_client.authentication import Authenticator, RestConfiguration
from deebot_client.const import COUNTRY_CHINA
from deebot_client.exceptions import (
    AuthenticationError,
    DeviceVerificationRequiredError,
    InvalidAuthenticationError,
)
from deebot_client.logging_filter import SanitizeFilter
from deebot_client.models import AccountCredentials, Credentials
from deebot_client.util import md5

APP_VERSION: Final = "3.16.1"
_V1_PREFIX: Final = "/v1/"
_V2_PREFIX: Final = "/v2/"
# Login result values of login2
_RESULT_SUCCESS: Final = "SUCCESS"
_RESULT_HIGH_RISK: Final = "HIGH_RISK"
_RESULT_PASSWORD_ERROR: Final = "PASSWORD_ERROR"
# Error code of login2 for a wrong password, sent before the account is locked
_CODE_WRONG_PASSWORD: Final = "10102"
_VERIFY_TYPE_LOGIN_RISK: Final = "EMAIL_LOGIN_RISK_CHECK"
# Values of these keys must not end up in debug logs
_EXTRA_SANITIZE_KEYS: Final = ("ticket", "verifyid")


def _keep_verification_data_out_of_logs() -> None:
    known = SanitizeFilter._SANITIZE_LOG_KEYS  # noqa: SLF001
    SanitizeFilter._SANITIZE_LOG_KEYS = (  # noqa: SLF001
        *known,
        *(key for key in _EXTRA_SANITIZE_KEYS if key not in known),
    )


class _AppAuthClient(deebot_auth._AuthClient):  # noqa: SLF001
    """Auth client with the login of the Ecovacs app."""

    def __init__(
        self,
        config: RestConfiguration,
        account_id: str,
        password: str,
        **kwargs: Any,
    ) -> None:
        super().__init__(config, account_id, md5(password), **kwargs)
        self._password = password
        self._meta["appVersion"] = APP_VERSION
        self._risk_ticket: str | None = None
        self._verify_id: str | None = None

    @override
    async def login(self) -> Credentials:
        """Login using username and password."""
        self._risk_ticket = self._verify_id = None
        try:
            data = await self._call_v2(
                "user/login2",
                {
                    "encryptAccount": await self._encrypt(self._account_id),
                    "encryptPwd": await self._encrypt(self._password),
                },
            )
        except InvalidAuthenticationError:
            raise
        except AuthenticationError as ex:
            if f"failure code {_CODE_WRONG_PASSWORD} " in str(ex):
                raise InvalidAuthenticationError("Wrong password") from ex
            raise
        return await self._complete(data)

    @override
    async def request_device_verification_code(self) -> None:
        """Request the emailed code for a login that needs verification."""
        if self._risk_ticket is None:
            raise AuthenticationError("No login is waiting for verification")
        response = await self._AuthClient__call_private_api(
            "user/sendEmailVerifyCode",
            {
                "encryptEmail": await self._encrypt(self._account_id),
                "verifyType": _VERIFY_TYPE_LOGIN_RISK,
                "supportChar": "N",
                "isForce": "N",
            },
        )
        verify_id = response.get("verifyId") if isinstance(response, dict) else None
        if not verify_id:
            raise AuthenticationError("Invalid verification code response")
        self._verify_id = str(verify_id)

    @override
    async def verify_device(self, verification_code: str) -> Credentials:
        """Complete the login with the emailed code."""
        if self._risk_ticket is None or self._verify_id is None:
            raise AuthenticationError("No login is waiting for verification")
        data = await self._call_v2(
            "user/loginByRiskVerify",
            {
                "riskTicket": self._risk_ticket,
                "encryptEmail": await self._encrypt(self._account_id),
                "verifyId": self._verify_id,
                "verifyCode": verification_code.strip(),
            },
        )
        credentials = await self._complete(data)
        self._risk_ticket = self._verify_id = None
        return credentials

    async def _complete(self, data: Any) -> Credentials:
        """Check the login result and finish the login."""
        result = data.get("loginResult") if isinstance(data, dict) else None
        if result == _RESULT_HIGH_RISK and (ticket := data.get("riskTicket")):
            self._risk_ticket = str(ticket)
            self._verify_id = None
            raise DeviceVerificationRequiredError(
                f"Login verification required ({data.get('loginRiskScene')})"
            )
        if result == _RESULT_PASSWORD_ERROR:
            raise InvalidAuthenticationError("Wrong password")
        if result != _RESULT_SUCCESS:
            raise AuthenticationError(f"Login rejected ({result})")
        return await self._AuthClient__complete_login(data, "Invalid login response")

    async def _encrypt(self, value: str) -> str:
        return await self._AuthClient__encrypt_account(value)

    async def _call_v2(self, endpoint: str, params: dict[str, str | int]) -> Any:
        """Call a signed endpoint of version 2 of the private API."""
        path = deebot_auth._PRIVATE_API_PATH_FORMAT.format(  # noqa: SLF001
            endpoint=endpoint, **self._meta
        ).replace(_V1_PREFIX, _V2_PREFIX, 1)
        return await self._AuthClient__do_auth_response(
            urljoin(self._config.login_url, path),
            self._AuthClient__sign(
                {**params, **self._AuthClient__request_metadata()},
                self._meta,
                deebot_auth._CLIENT_KEY,  # noqa: SLF001
                deebot_auth._CLIENT_SECRET,  # noqa: SLF001
            ),
        )


def create_authenticator(
    config: RestConfiguration,
    account_id: str,
    password: str,
    *,
    self_hosted: bool,
    account_credentials: AccountCredentials | None = None,
) -> Authenticator:
    """Return an authenticator that uses the login of the Ecovacs app."""
    authenticator = Authenticator(
        config, account_id, md5(password), account_credentials=account_credentials
    )
    if not self_hosted and config.country != COUNTRY_CHINA:
        _keep_verification_data_out_of_logs()
        authenticator._auth_client = _AppAuthClient(  # noqa: SLF001
            config,
            account_id,
            password,
            on_account_credentials=authenticator._set_account_credentials,  # noqa: SLF001
        )
    return authenticator
