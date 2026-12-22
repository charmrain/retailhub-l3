"""Small Python port of Map Analysis auth/contracts.mjs and ldap-provider.mjs.

One employee bind and one self-search on the same connection. No service
account, native process, retrying strategy, discovery or per-request config IO.
Source provenance and intentional differences: docs/LDAP_Login_Access_Implementation_2026-11-13.md.
"""
import logging
import re
import ssl
from dataclasses import dataclass
from functools import lru_cache
from time import perf_counter
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from ldap3 import ENCRYPT, NONE, NTLM, Connection, Server, Tls
from ldap3.core.exceptions import LDAPException, LDAPInvalidCredentialsResult


logger = logging.getLogger(__name__)


class SignInFailed(Exception):
    pass


class DirectoryUnavailable(Exception):
    pass


@dataclass(frozen=True)
class Account:
    user: str
    canonical_account: str
    upn: str


@dataclass(frozen=True)
class Principal:
    sid: str
    upn: str
    display_name: str
    timings: dict
    member_of: tuple[str, ...] = ()


def normalize_account(value, domain, suffix):
    """Port of normalizeAccount; the expected domain is configuration, not an eight-user list."""
    if not isinstance(value, str) or len(value) > 160 or value.strip() != value:
        raise SignInFailed()
    user = value
    if "\\" in value:
        supplied_domain, user = value.split("\\", 1)
        if supplied_domain.casefold() != domain.casefold():
            raise SignInFailed()
    elif "@" in value:
        user, supplied_suffix = value.split("@", 1)
        if supplied_suffix.casefold() != suffix.casefold():
            raise SignInFailed()
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", user):
        raise SignInFailed()
    user = user.lower()
    return Account(user, domain.lower() + "\\" + user, user + "@" + suffix.lower())


def escape_filter(value):
    """Port of escapeFilter: escape only LDAP filter literal characters."""
    return re.sub(r"[\x00()*\\]", lambda match: "\\" + format(ord(match[0]), "02x"), value)


def decode_sid(value):
    """Port of decodeSID, using the same binary layout and bounds."""
    if not isinstance(value, bytes) or len(value) < 12 or value[0] != 1 or not 1 <= value[1] <= 15 or len(value) != 8 + 4 * value[1]:
        raise DirectoryUnavailable()
    authority = int.from_bytes(value[2:8], "big")
    return "S-1-" + str(authority) + "".join("-" + str(int.from_bytes(value[i:i + 4], "little")) for i in range(8, len(value), 4))


def scalar(value):
    return value[0] if isinstance(value, list) and len(value) == 1 else (None if isinstance(value, list) else value)


class LdapDirectory:
    def __init__(self):
        self.domain = settings.LDAP_DOMAIN
        self.suffix = settings.LDAP_UPN_SUFFIX
        self.base_dn = settings.LDAP_BASE_DN
        self.domain_sid = settings.LDAP_DOMAIN_SID
        self.timeout = settings.LDAP_TIMEOUT_SECONDS
        uri = urlsplit(settings.LDAP_URI)
        if (uri.scheme not in {"ldap", "ldaps"} or not uri.hostname or uri.username or uri.password
                or uri.path or uri.query or uri.fragment or not all((self.domain, self.suffix, self.base_dn, self.domain_sid))
                or self.timeout < 1):
            raise ImproperlyConfigured("LDAP requires URI, domain, UPN suffix, base DN, domain SID and a positive timeout.")
        self.use_ssl = uri.scheme == "ldaps"
        # Constructed once per Django worker; Server(get_info=NONE) does not contact AD.
        tls = Tls(validate=ssl.CERT_REQUIRED, ca_certs_file=settings.LDAP_CA_FILE or None) if self.use_ssl else None
        self.server = Server(uri.hostname, port=uri.port or (636 if self.use_ssl else 389), use_ssl=self.use_ssl,
                             tls=tls, get_info=NONE, connect_timeout=self.timeout)

    def authenticate(self, username, password, *, include_groups=False):
        account = normalize_account(username, self.domain, self.suffix)
        if not isinstance(password, str) or not password or len(password.encode("utf-8")) > 1024 or "\0" in password:
            raise SignInFailed()
        connection = None
        timings = {}
        stage = "connection"
        entry_count = reference_count = None
        try:
            connection = Connection(self.server, user=account.canonical_account, password=password,
                                    authentication=NTLM, session_security=None if self.use_ssl else ENCRYPT,
                                    auto_referrals=False, receive_timeout=self.timeout, raise_exceptions=True)
            stage = "bind"
            started = perf_counter()
            if not connection.bind():
                if connection.result.get("result") == 49:
                    raise SignInFailed()
                raise DirectoryUnavailable()
            timings["bind_ms"] = round((perf_counter() - started) * 1000, 3)
            query = ("(&(objectCategory=person)(objectClass=user)(sAMAccountName=" + escape_filter(account.user)
                     + ")(userPrincipalName=" + escape_filter(account.upn) + "))")
            stage = "self_search"
            started = perf_counter()
            attributes = ["sAMAccountName", "userPrincipalName", "objectSid", "displayName", "userAccountControl"]
            if include_groups:
                attributes.append("memberOf")
            found = connection.search(self.base_dn, query, search_scope="SUBTREE", dereference_aliases="NEVER",
                                      size_limit=2, time_limit=self.timeout,
                                      attributes=attributes)
            timings["search_ms"] = round((perf_counter() - started) * 1000, 3)
            rows = [row for row in connection.response if row.get("type") == "searchResEntry"]
            entry_count = len(rows)
            reference_count = sum(row.get("type") == "searchResRef" for row in connection.response)
            # AD domain-root searches can include partition references beside the exact user.
            # auto_referrals=False leaves them unfollowed; only the unique entry is validated.
            if not found or entry_count != 1:
                raise DirectoryUnavailable()
            stage = "identity"
            entry = rows[0]
            attributes = entry["attributes"]
            sam, upn = scalar(attributes.get("sAMAccountName")), scalar(attributes.get("userPrincipalName"))
            sid = decode_sid(scalar(entry["raw_attributes"].get("objectSid")))
            flags = int(scalar(attributes.get("userAccountControl")))
            if (not isinstance(sam, str) or sam.casefold() != account.user or not isinstance(upn, str)
                    or upn.casefold() != account.upn or not sid.startswith(self.domain_sid + "-")
                    or len(sid.split("-")) != 8 or flags < 0 or not flags & 512 or flags & 2):
                raise SignInFailed()
            name = scalar(attributes.get("displayName"))
            name = re.sub(r"[\x00-\x1f\x7f]", "", name)[:200] if isinstance(name, str) else account.user
            memberships = (attributes.get("memberOf") or ()) if include_groups else ()
            if isinstance(memberships, str):
                memberships = (memberships,)
            return Principal(sid, account.upn, name, timings,
                             tuple(dn for dn in memberships if isinstance(dn, str)))
        except LDAPInvalidCredentialsResult:
            raise SignInFailed() from None
        except (DirectoryUnavailable, LDAPException, OSError, ValueError, KeyError, TypeError) as error:
            result = getattr(connection, "result", None)
            logger.warning("LDAP sign-in unavailable stage=%s error=%s result=%s entries=%s references=%s",
                           stage, type(error).__name__, result.get("result") if isinstance(result, dict) else None,
                           entry_count, reference_count)
            raise DirectoryUnavailable() from None
        finally:
            if connection is not None:
                try:
                    connection.unbind()
                except (LDAPException, OSError):
                    pass


@lru_cache(maxsize=1)
def get_directory():
    return LdapDirectory()
