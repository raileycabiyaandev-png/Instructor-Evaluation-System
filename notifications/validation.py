
import logging
from functools import lru_cache

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email

logger = logging.getLogger(__name__)

# Reserved for documentation/testing by RFC 2606 / RFC 6761 - never real inboxes.
PLACEHOLDER_DOMAINS = {"example.com", "example.org", "example.net"}
PLACEHOLDER_TLDS = {"test", "example", "invalid", "localhost", "local"}


def check_email(address):
    """Returns (True, "") if OK, or (False, "reason the admin can understand")."""
    address = (address or "").strip()
    if not address:
        return False, "No email address"

    try:
        validate_email(address)
    except ValidationError:
        return False, "Invalid email format"

    domain = address.rsplit("@", 1)[1].lower()
    if domain in PLACEHOLDER_DOMAINS or domain.rsplit(".", 1)[-1] in PLACEHOLDER_TLDS:
        return False, "Placeholder email domain (not a real inbox)"

    if getattr(settings, "EMAIL_CHECK_MX", True) and not domain_accepts_mail(domain):
        return False, f"The domain '{domain}' does not receive email (typo?)"

    return True, ""


@lru_cache(maxsize=512)  # 30 Gmail students = 1 DNS lookup, not 30
def domain_accepts_mail(domain):
    try:
        import dns.exception
        import dns.resolver
    except ImportError:
        logger.warning("dnspython not installed: skipping email domain check.")
        return True

    try:
        dns.resolver.resolve(domain, "MX", lifetime=3)
        return True
    except dns.resolver.NXDOMAIN:
        return False                      # domain does not exist at all
    except dns.resolver.NoAnswer:
        # No MX: mail may still go to the domain's own address (A record).
        try:
            dns.resolver.resolve(domain, "A", lifetime=3)
            return True
        except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
            return False
        except dns.exception.DNSException:
            return True
    except dns.exception.DNSException:
        return True                       # DNS slow/down: don't block the student