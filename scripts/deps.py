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
    # Keep last-known listings; refresh remains disabled pending a verified replacement source.
    "cinemaone": ChannelOwner("cinemaone", "retained", "no-verified-source", required=False, enabled=False),
    # GMA Pinoy TV is reserved for Filmtheque-only ownership.
    # EPG.PW exception is restricted to TFC only; use the US feed in Pacific time.
    "tfc": ChannelOwner("tfc", "epgpw", "474984", "https://epg.pw/api/epg.xml?channel_id=474984&timezone=QW1lcmljYS9Mb3NfQW5nZWxlcw%3D%3D", 8, required=True, enabled=True),
    "gmapinoytv_asia": ChannelOwner(
        "gmapinoytv_asia", "filmtheque", "gma-pinoy-tv-sg",
        "https://www.filmtheque.com/en/guide/channel/gma-pinoy-tv-sg", 8,
    ),
    "kapatid_tv5": ChannelOwner("kapatid_tv5", "tvpassport", "11379", "https://www.tvpassport.com/tv-listings/stations/kapatid-tv5/11379", 8, required=True, enabled=True),
    "pbo": ChannelOwner("pbo", "clickthecity", "142", "https://www.clickthecity.com/tv/channels/pbo"),
    "kapamilya_channel": ChannelOwner("kapamilya_channel", "clickthecity", "184", "https://www.clickthecity.com/tv/channels/kapamilya-channel"),
    "solar_flix": ChannelOwner("solar_flix", "clickthecity", "137", "https://www.clickthecity.com/tv/channels/solar-flix"),
    "viva_cinema": ChannelOwner("viva_cinema", "clickthecity", "155", "https://www.clickthecity.com/tv/channels/viva-cinema"),
    # StreamFix is the sole authoritative source for GMA 7 and GTV.
    # Keep the two channel owners separate while sharing the Philippines guide;
    # do not fall back to ClickTheCity or another provider on source failure.
    "gma": ChannelOwner("gma", "streamfix", "philippines", "https://www.streamfix.io/en/tv-guide/philippines", 8),
    "gtv": ChannelOwner("gtv", "streamfix", "philippines", "https://www.streamfix.io/en/tv-guide/philippines", 8),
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
        if owner.kind not in {"retained", "clickthecity", "combined_ph", "ontvtonight", "filmtheque", "streamfix", "tvpassport", "epgpw"}:
            raise ValueError(f"unsupported source kind {owner.kind!r} for {owner.channel_id}")
        if not owner.source_id:
            raise ValueError(f"missing source id for {owner.channel_id}")
        if owner.enabled and owner.kind in {"clickthecity", "ontvtonight", "filmtheque", "tvpassport", "epgpw"} and not owner.url:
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
