"""Garde-fou SSRF durci pour `fetch_source(url)` (§6.B & §8)."""

import ipaddress
import socket
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpx

IPAddr = ipaddress.IPv4Address | ipaddress.IPv6Address
DnsResolver = Callable[[str, int], list[str]]

DEFAULT_FETCH_MAX_BYTES = 5 * 1024 * 1024  # 5 Mo post-décompression
DEFAULT_MAX_REDIRECTS = 5

_ALLOWED_SCHEMES = frozenset({"http", "https"})
_SCHEME_DEFAULT_PORT = {"http": 80, "https": 443}
_ALLOWED_PORTS = frozenset({80, 443})
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

_BLOCKED_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
        "metadata.google.internal",
    }
)
_BLOCKED_HOSTNAME_SUFFIXES = (".localhost", ".local", ".internal", ".arpa", ".home")

_BLOCKED_IPV4_NETWORKS: tuple[ipaddress.IPv4Network, ...] = (
    ipaddress.IPv4Network("0.0.0.0/8"),
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("100.64.0.0/10"),  # CGNAT (§6.B)
    ipaddress.IPv4Network("127.0.0.0/8"),
    ipaddress.IPv4Network("169.254.0.0/16"),  # Link-local / Cloud Metadata
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.0.0.0/24"),
    ipaddress.IPv4Network("192.0.2.0/24"),
    ipaddress.IPv4Network("192.168.0.0/16"),
    ipaddress.IPv4Network("198.18.0.0/15"),
    ipaddress.IPv4Network("198.51.100.0/24"),
    ipaddress.IPv4Network("203.0.113.0/24"),
    ipaddress.IPv4Network("224.0.0.0/4"),  # Multicast
    ipaddress.IPv4Network("240.0.0.0/4"),  # Réservé
)

_BLOCKED_IPV6_NETWORKS: tuple[ipaddress.IPv6Network, ...] = (
    ipaddress.IPv6Network("::/128"),
    ipaddress.IPv6Network("::1/128"),
    ipaddress.IPv6Network("::ffff:0:0/96"),  # IPv4-mappé (§6.B)
    ipaddress.IPv6Network("64:ff9b::/96"),  # NAT64
    ipaddress.IPv6Network("100::/64"),
    ipaddress.IPv6Network("2001:db8::/32"),
    ipaddress.IPv6Network("fc00::/7"),  # ULA locales (§6.B)
    ipaddress.IPv6Network("fe80::/10"),  # Link-local (§6.B)
    ipaddress.IPv6Network("ff00::/8"),  # Multicast
)


class SSRFBlockedError(ValueError):
    """Levée lorsque l'URL cible viole la politique anti-SSRF ou la limite de taille."""


@dataclass(frozen=True)
class ValidatedTarget:
    """Cible réseau validée et épinglée à une adresse IP publique explicite."""

    url: str
    scheme: str
    host: str
    port: int
    path_and_query: str
    resolved_ip: str
    all_resolved_ips: tuple[str, ...]

    @property
    def host_header(self) -> str:
        default_port = _SCHEME_DEFAULT_PORT[self.scheme]
        if self.port == default_port:
            return f"[{self.host}]" if ":" in self.host else self.host
        host_fmt = f"[{self.host}]" if ":" in self.host else self.host
        return f"{host_fmt}:{self.port}"

    @property
    def pinned_url(self) -> str:
        ip_obj = ipaddress.ip_address(self.resolved_ip)
        ip_fmt = f"[{self.resolved_ip}]" if ip_obj.version == 6 else self.resolved_ip
        return f"{self.scheme}://{ip_fmt}:{self.port}{self.path_and_query}"


@dataclass(frozen=True)
class FetchedWebPayload:
    """Contenu brut téléchargé sous protection SSRF."""

    requested_url: str
    final_url: str
    resolved_ip: str
    status_code: int
    content_type: str
    encoding: str
    body_bytes: bytes


def check_blocked_ip(raw_ip: str) -> str | None:
    """Retourne un motif de blocage si l'IP est interdite (privée/CGNAT/locale/mappée), sinon None."""
    cleaned = raw_ip.split("%", 1)[0].strip()
    try:
        ip: IPAddr = ipaddress.ip_address(cleaned)
    except ValueError:
        return f"Adresse IP invalide : '{raw_ip}'."

    if isinstance(ip, ipaddress.IPv4Address):
        for net in _BLOCKED_IPV4_NETWORKS:
            if ip in net:
                return f"Plage IPv4 interdite ({net}) : {ip}."
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
            or not ip.is_global
        ):
            return f"Adresse IPv4 non publique interdite : {ip}."
        return None

    for net6 in _BLOCKED_IPV6_NETWORKS:
        if ip in net6:
            return f"Plage IPv6 interdite ({net6}) : {ip}."
    if (
        ip.ipv4_mapped is not None
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    ):
        return f"Adresse IPv6 non publique interdite : {ip}."
    return None


def default_dns_resolver(host: str, port: int) -> list[str]:
    """Résout le nom d'hôte via DNS système et retourne toutes les adresses IP dédoublonnées."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise SSRFBlockedError(f"Échec de résolution DNS pour '{host}': {exc}") from exc

    ips: list[str] = []
    for _family, _socktype, _proto, _canonname, sockaddr in infos:
        raw_ip = str(sockaddr[0])
        if raw_ip not in ips:
            ips.append(raw_ip)
    return ips


def _host_matches_allowlist(host: str, allowed_domains: list[str]) -> bool:
    norm_host = host.lower().rstrip(".")
    for entry in allowed_domains:
        domain = entry.strip().lower().lstrip(".").rstrip(".")
        if not domain:
            continue
        if norm_host == domain or norm_host.endswith(f".{domain}"):
            return True
    return False


def validate_and_pin_url(
    url: str,
    *,
    allowed_domains: list[str] | None = None,
    dns_resolver: DnsResolver = default_dns_resolver,
) -> ValidatedTarget:
    """Valide schéma/port/domaine/DNS et épingle une IP publique vérifiée."""
    parsed = urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise SSRFBlockedError(f"Schéma URL interdit : '{parsed.scheme}'.")
    if parsed.username is not None or parsed.password is not None:
        raise SSRFBlockedError("Les identifiants intégrés dans l'URL sont interdits.")
    if not parsed.hostname:
        raise SSRFBlockedError("Nom d'hôte manquant dans l'URL.")

    host = parsed.hostname.lower().rstrip(".")
    if host in _BLOCKED_HOSTNAMES or host.endswith(_BLOCKED_HOSTNAME_SUFFIXES):
        raise SSRFBlockedError(f"Nom d'hôte interne/local interdit : '{host}'.")

    try:
        explicit_port = parsed.port
    except ValueError as exc:
        raise SSRFBlockedError("Port URL invalide.") from exc
    port = explicit_port if explicit_port is not None else _SCHEME_DEFAULT_PORT[scheme]
    if port not in _ALLOWED_PORTS:
        raise SSRFBlockedError(f"Port {port} interdit (seuls 80 et 443 sont autorisés).")

    if allowed_domains and not _host_matches_allowlist(host, allowed_domains):
        raise SSRFBlockedError(f"Domaine '{host}' hors liste blanche autorisée.")

    # Vérifie si l'hôte est déjà un littéral IP ou nécessite une résolution DNS
    try:
        ipaddress.ip_address(host.split("%", 1)[0])
        resolved_ips = [host]
    except ValueError:
        resolved_ips = dns_resolver(host, port)

    if not resolved_ips:
        raise SSRFBlockedError(f"Aucune adresse IP résolue pour '{host}'.")

    for raw_ip in resolved_ips:
        reason = check_blocked_ip(raw_ip)
        if reason is not None:
            raise SSRFBlockedError(f"SSRF bloqué pour '{host}' -> {reason}")

    path = parsed.path or "/"
    path_and_query = f"{path}?{parsed.query}" if parsed.query else path

    return ValidatedTarget(
        url=url.strip(),
        scheme=scheme,
        host=host,
        port=port,
        path_and_query=path_and_query,
        resolved_ip=resolved_ips[0],
        all_resolved_ips=tuple(resolved_ips),
    )


def safe_fetch_bytes(
    url: str,
    *,
    allowed_domains: list[str] | None = None,
    max_bytes: int = DEFAULT_FETCH_MAX_BYTES,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    timeout_seconds: float = 15.0,
    dns_resolver: DnsResolver = default_dns_resolver,
    transport: httpx.BaseTransport | None = None,
) -> FetchedWebPayload:
    """Télécharge une URL via IP épinglée, re-validation des redirections et plafond 5 Mo."""
    current_url = url.strip()
    target = validate_and_pin_url(
        current_url,
        allowed_domains=allowed_domains,
        dns_resolver=dns_resolver,
    )

    with httpx.Client(
        follow_redirects=False,
        trust_env=False,
        timeout=timeout_seconds,
        transport=transport,
    ) as client:
        for _redirect_hop in range(max_redirects + 1):
            headers = {
                "Host": target.host_header,
                "User-Agent": "SecondBrainCore/1.2.1 (+local-fetch)",
                "Accept": "text/html,text/markdown,text/plain,application/json;q=0.9,*/*;q=0.1",
            }
            extensions: dict[str, str] = {}
            if target.scheme == "https":
                extensions["sni_hostname"] = target.host

            with client.stream(
                "GET",
                target.pinned_url,
                headers=headers,
                extensions=extensions,
            ) as response:
                if response.status_code in _REDIRECT_STATUSES:
                    location = response.headers.get("location")
                    if not location:
                        raise SSRFBlockedError("Redirection HTTP sans en-tête Location.")
                    current_url = urljoin(current_url, location)
                    target = validate_and_pin_url(
                        current_url,
                        allowed_domains=allowed_domains,
                        dns_resolver=dns_resolver,
                    )
                    continue

                if response.status_code >= 400:
                    raise SSRFBlockedError(
                        f"Échec HTTP {response.status_code} lors du téléchargement de '{current_url}'."
                    )

                content_length = response.headers.get("content-length")
                if content_length is not None:
                    try:
                        declared_len = int(content_length)
                    except ValueError:
                        declared_len = -1
                    if declared_len > max_bytes:
                        raise SSRFBlockedError(
                            f"Réponse trop volumineuse ({declared_len} octets > {max_bytes})."
                        )

                chunks: list[bytes] = []
                total_decompressed = 0
                for chunk in response.iter_bytes(chunk_size=65536):
                    total_decompressed += len(chunk)
                    if total_decompressed > max_bytes:
                        raise SSRFBlockedError(
                            f"Corps décompressé > {max_bytes} octets (limite anti-bombe atteinte)."
                        )
                    if response.num_bytes_downloaded > max_bytes * 2:
                        raise SSRFBlockedError("Flux réseau compressé anormalement volumineux.")
                    chunks.append(chunk)

                content_type = response.headers.get("content-type", "text/plain")
                encoding = response.encoding or "utf-8"
                return FetchedWebPayload(
                    requested_url=url.strip(),
                    final_url=current_url,
                    resolved_ip=target.resolved_ip,
                    status_code=response.status_code,
                    content_type=content_type,
                    encoding=encoding,
                    body_bytes=b"".join(chunks),
                )

    raise SSRFBlockedError(f"Trop de redirections HTTP (> {max_redirects}).")
