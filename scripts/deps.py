"""Single source-of-truth registry for Philippine EPG channel ownership."""
from dataclasses import dataclass

@dataclass(frozen=True)
class ChannelOwner:
    channel_id: str
    kind: str
    source_id: str
    url: str = ""
    min_rows: int = 8
    required: bool = True
    enabled: bool = True

DEFAULT_REGISTRY = {
    "cinemaone": ChannelOwner("cinemaone", "epgpw", "492842"),
    # GMA Pinoy TV is reserved for Filmtheque-only ownership; no EPG.PW fallback.
    "tfc": ChannelOwner("tfc", "epgpw", "474984"),
    "gmapinoytv_asia": ChannelOwner(
        "gmapinoytv_asia", "filmtheque", "gma-pinoy-tv-sg",
        "https://www.filmtheque.com/en/guide/channel/gma-pinoy-tv-sg", 8,
    ),
    "kapatid_tv5": ChannelOwner("kapatid_tv5", "epgpw", "464818"),
    "pbo": ChannelOwner("pbo", "clickthecity", "142", "https://www.clickthecity.com/tv/channels/pbo"),
    "kapamilya_channel": ChannelOwner("kapamilya_channel", "clickthecity", "184", "https://www.clickthecity.com/tv/channels/kapamilya-channel"),
    "solar_flix": ChannelOwner("solar_flix", "clickthecity", "137", "https://www.clickthecity.com/tv/channels/solar-flix"),
    "viva_cinema": ChannelOwner("viva_cinema", "clickthecity", "155", "https://www.clickthecity.com/tv/channels/viva-cinema"),
    # GMA's ClickTheCity endpoint has intermittently returned HTTP 503. Keep refreshing it,
    # but do not fail the entire publication when this source is temporarily unavailable;
    # the updater safely preserves the last known GMA schedule on source failure.
    "gma": ChannelOwner("gma", "clickthecity", "2", "https://www.clickthecity.com/tv/channels/gma", required=False),
    # ClickTheCity currently publishes an explicit "No schedule is currently published"
    # page for GTV. Keep its last-known guide and retry on the next poll without
    # treating an upstream no-schedule state as a failed publication.
    "gtv": ChannelOwner("gtv", "clickthecity", "143", "https://www.clickthecity.com/tv/channels/gtv", 4, required=False),
    "tv5": ChannelOwner("tv5", "clickthecity", "5", "https://www.clickthecity.com/tv/channels/tv5", 4),
    "jeepney_tv": ChannelOwner("jeepney_tv", "clickthecity", "179", "https://www.clickthecity.com/tv/channels/jeepney-tv", 4),
    # Netid 13 is Philippine ANC, not verified for the Singapore feed.
    # Keep documented but disabled until a Singapore-specific source is verified.
    "anc_singapore": ChannelOwner("anc_singapore", "clickthecity", "13", "https://www.clickthecity.com/tv/channels/anc", 4, required=False, enabled=False),
    "gma_news_tv_410428": ChannelOwner("gma_news_tv_410428", "combined_ph", "491164"),
    "gma_life_tv_410427": ChannelOwner("gma_life_tv_410427", "combined_ph", "491154"),
}

def validate_registry(registry):
    seen = set()
    for key, owner in registry.items():
        if key != owner.channel_id:
            raise ValueError(f"registry key {key!r} does not match channel {owner.channel_id}")
        if owner.channel_id in seen:
            raise ValueError(f"multiple source owners configured for {owner.channel_id}")
        if owner.kind not in {"epgpw", "clickthecity", "combined_ph", "ontvtonight", "filmtheque"}:
            raise ValueError(f"unsupported source kind {owner.kind!r} for {owner.channel_id}")
        if not owner.source_id:
            raise ValueError(f"missing source id for {owner.channel_id}")
        if owner.kind in {"clickthecity", "ontvtonight", "filmtheque"} and not owner.url:
            raise ValueError(f"missing source URL for {owner.channel_id} ({owner.kind})")
        seen.add(owner.channel_id)
    return registry

validate_registry(DEFAULT_REGISTRY)

def required_channel_ids(registry=DEFAULT_REGISTRY):
    """Return targets whose configured owner is verified and mandatory."""
    return {key for key, owner in registry.items() if owner.required}

def enabled_clickthecity_owners(registry=DEFAULT_REGISTRY):
    """Return only explicitly enabled ClickTheCity owners for live refresh."""
    return tuple(owner for owner in registry.values() if owner.kind == "clickthecity" and owner.enabled)

def is_placeholder_owner(owner):
    """True when source ID is a known placeholder rather than a verified ID."""
    return owner.source_id.strip() in {"", "0"}
