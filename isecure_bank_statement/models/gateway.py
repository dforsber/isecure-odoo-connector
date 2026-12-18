# SPDX-License-Identifier: AGPL-3.0-or-later
"""The host owns Data credentials. No caller-supplied URLs or account overrides."""

import json
import os
import re
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path

from isecure_client import ApiError, ISECureClient, Mode, ResponseError, SessionError
from requests import RequestException

from .camt import KIND, Hold, require
from .vault import PREFIX

PROFILE = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}")
TEST = "https://ws-api.test.isecure.fi/v2"
LIVE = "https://ws-api.isecure.fi/v2"
CREDENTIALS = ("api_key", "company", "email", "name", "password", "phone")


def file_profile(alias):
    """Default server-side provider. Alias validation happens before dispatch."""
    folder = Path(os.environ["ISECURE_PROFILES"])
    profile = folder / f"{alias}.json"
    require(
        folder.is_absolute() and not profile.stat().st_mode & 0o007,
        "Store profiles in an absolute, private directory. Remove access for other users.",
    )
    return json.loads(profile.read_text(encoding="utf-8"))


def read_profile(connection):
    alias = connection.profile
    require(isinstance(alias, str) and PROFILE.fullmatch(alias), "Invalid server profile name.")
    try:
        # A hosting add-on may supply a private provider. Never fall back on provider failure.
        load = getattr(connection, "_load_data_profile", None)
        if alias.startswith(PREFIX):
            settings = connection.env["isecure.data.access"]._read_access(connection)
        else:
            settings = load() if load else file_profile(alias)
        binding = {
            "database": connection.env.cr.dbname,
            "company_id": connection.company_id.id,
            "journal_id": connection.journal_id.id,
            "iban": connection.iban,
            "bank": connection.bank,
        }
        require(
            isinstance(settings["binding"], dict)
            and all(
                isinstance(settings["binding"].get(k), int)
                and not isinstance(settings["binding"][k], bool)
                for k in ("company_id", "journal_id")
            )
            and settings["binding"] == binding,
            "Profile binding mismatch. Ask the administrator to verify the journal.",
        )
        credentials = {k: settings["data"][k] for k in CREDENTIALS}
        require(
            all(isinstance(v, str) and v.strip() for v in credentials.values()),
            "Incomplete Data profile. Ask the administrator to check the settings.",
        )
    except (OSError, KeyError, TypeError, ValueError):
        raise Hold(
            "Data profile unavailable. Ask the administrator to mount the matching profile."
        ) from None
    return settings


def client_for(connection, *, profile=None, provider=None):
    settings = read_profile(connection) if profile is None else profile
    credentials = {k: settings["data"][k] for k in CREDENTIALS}
    require(
        version("isecure-client").split(".")[0] == "2",
        "Install a compatible ISECure Python SDK 2.x.",
    )
    simulator = connection.bank == "simulator"
    if connection.bank == "holvi":
        require(os.getenv("ISECURE_ENABLE_HOLVI_READ") == "yes", "Holvi access is not active on this host.")
    if connection.bank in ("maventa", "mobilepay"):
        require(provider == connection.bank, "This connection can only read its own provider.")
    require(
        simulator
        or os.environ.get("ISECURE_ENABLE_PRODUCTION") == "yes"
        or (provider == "maventa" and os.environ.get("ISECURE_ENABLE_MAVENTA_READ") == "yes"),
        "Live access is disabled on this server.",
    )
    options = {}
    if provider:
        require(provider in ("maventa", "mobilepay"), "Unknown provider.")
        if not simulator:
            allowed = settings.get("providers")
            require(
                isinstance(allowed, list) and provider in allowed,
                "Enable this provider in the journal-bound server profile first.",
            )
    if not provider and not simulator and os.getenv("ISECURE_ENCRYPTED_TRANSFERS") == "yes":
        options["encrypted_transfers"] = True
    factory = getattr(connection, "_get_http_session", None)
    session = None
    try:
        session = factory() if factory else None
        if session is not None:
            options["http_session"] = session
        return ISECureClient(
            **options,
            **credentials,
            bank=provider if provider and not simulator else connection.bank,
            mode=Mode.DATA,
            public_key="",
            base_url=TEST if simulator else LIVE,
        )
    except (TypeError, ValueError):
        if session is not None:
            session.close()
        raise Hold("Check SDK compatibility and Data profile settings.") from None


def refusal(code):
    if code == "24":
        return Hold("File not available yet. Check the listing again before retrying.")
    if code in ("01", "07"):
        return Hold("Access refused. Verify the Data account, entitlement and bank agreement.")
    return Hold(
        "File Exchange refused the request. Check the bank connection with your administrator."
    )


@contextmanager
def session(connection, *, profile=None, provider=None):
    options = {}
    if profile is not None:
        options["profile"] = profile
    if provider:
        options["provider"] = provider
    client = client_for(connection, **options)
    try:
        client.ensure_data_session()
        yield client
    except ApiError as error:
        if error.response.status_code == 401:
            raise Hold(
                "Session refused. Check Data login and retry the queued reference later."
            ) from None
        raise refusal(error.response_code) from None
    except ResponseError as error:
        raise refusal(error.response_code) from None
    except SessionError:
        raise Hold("Data login needs attention. Complete setup outside Odoo.") from None
    except RequestException:
        raise Hold(
            "Network failure. The bank may have marked this file downloaded. Retry by reference."
        ) from None
    except ValueError:
        raise Hold("Invalid response. Check the service and SDK version.") from None
    finally:
        try:
            if client.is_authenticated():
                client.logout()
        except (RequestException, SessionError, ValueError):
            pass
        finally:
            transport = getattr(client, "http_session", None)
            if transport is not None:
                transport.close()


def references(client, kind=KIND):
    data = client.list_files(kind, "ALL")["data"]
    if data.get("ResponseCode") != "00":
        raise refusal(data.get("ResponseCode"))
    files = data.get("FileDescriptors")
    require(isinstance(files, list), "Incomplete listing. Verify the connection and try again.")
    refs = []
    for item in files:
        require(
            isinstance(item, dict) and item.get("FileType") == kind,
            "Unexpected file type in listing. Check the bank file profile.",
        )
        ref = item.get("FileReference")
        require(
            isinstance(ref, str) and ref.strip() and len(ref) <= 256 and ref.isprintable(),
            "Invalid bank file reference. Ask the bank to check its listing.",
        )
        refs.append(ref)
    return list(dict.fromkeys(refs))
