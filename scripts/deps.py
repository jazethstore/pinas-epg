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
    # StreamingTVGuides currently matches the live Cinema One broadcast.
    # Its page explicitly labels schedule times as UTC; updater converts to LA.
    "cinemaone": ChannelOwner(
        "cinemaone", "streamingtvguides", "CINEONE",
        "https://streamingtvguides.com/Channel/CINEONE", 8,
        required=True, enabled=True,
    ),
    # Filmtheque is paused at the owner's request; GMA Pinoy remains best-effort.
    # TFC US listings use StreamingTVGuides FILPEHD; page times are UTC.
    "tfc": ChannelOwner(
        "tfc", "streamingtvguides", "FILPEHD",
        "https://streamingtvguides.com/Channel/FILPEHD", 8,
        required=True, enabled=True,
    ),
    "gmapinoytv_asia": ChannelOwner(
        "gmapinoytv_asia", "epg_pw", "491168",
        "https://epg.pw/api/epg.xml?channel_id=491168", 8,
        required=False, enabled=True,
    ),
    "kapatid_tv5": ChannelOwner("kapatid_tv5", "tvpassport", "11379", "https://www.tvpassport.com/tv-listings/stations/kapatid-tv5/11379", 8, required=True, enabled=True),
    "pbo": ChannelOwner("pbo", "clickthecity", "142", "https://www.clickthecity.com/tv/channels/pbo"),
    "kapamilya_channel": ChannelOwner("kapamilya_channel", "clickthecity", "184", "https://www.clickthecity.com/tv/channels/kapamilya-channel"),
    "solar_flix": ChannelOwner("solar_flix", "clickthecity", "137", "https://www.clickthecity.com/tv/channels/solar-flix"),
    "viva_cinema": ChannelOwner("viva_cinema", "clickthecity", "155", "https://www.clickthecity.com/tv/channels/viva-cinema"),
    # GMA 7 and GTV now use their verified ClickTheCity channel network IDs.
    "gma": ChannelOwner("gma", "clickthecity", "2", "https://www.clickthecity.com/tv/channels/gma", 8),
    "gtv": ChannelOwner("gtv", "clickthecity", "143", "https://www.clickthecity.com/tv/channels/gtv", 8),
    "tv5": ChannelOwner("tv5", "clickthecity", "5", "https://www.clickthecity.com/tv/channels/tv5", 4),
    "jeepney_tv": ChannelOwner("jeepney_tv", "clickthecity", "179", "https://www.clickthecity.com/tv/channels/jeepney-tv", 4),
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
        if owner.kind not in {"retained", "clickthecity", "combined_ph", "ontvtonight", "filmtheque", "streamfix", "tvpassport", "streamingtvguides", "epg_pw"}:
            raise ValueError(f"unsupported source kind {owner.kind!r} for {owner.channel_id}")
        if owner.kind == "epg_pw" and (owner.channel_id, owner.source_id, owner.url) != (
            "gmapinoytv_asia", "491168", "https://epg.pw/api/epg.xml?channel_id=491168"
        ):
            raise ValueError("EPG.pw is approved only for GMA Pinoy TV Singapore 491168")
        if not owner.source_id:
            raise ValueError(f"missing source id for {owner.channel_id}")
        if owner.enabled and owner.kind in {"clickthecity", "ontvtonight", "filmtheque", "tvpassport", "streamingtvguides", "epg_pw"} and not owner.url:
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

# Explicitly approved Singapore feed, not a second owner or a generic failover.
GMA_PINOY_BACKUP_KIND = "epg_pw"
GMA_PINOY_BACKUP_ID = "491168"
GMA_PINOY_BACKUP_URL = "https://epg.pw/api/epg.xml?channel_id=491168"


def source_identity_matches(channel_id, owner, record):
    """Only the registered owner or the explicitly approved GMA Asia backup."""
    identity = (record.get("source_kind"), str(record.get("source_id", "")))
    return identity == (owner.kind, str(owner.source_id)) or (
        channel_id == "gmapinoytv_asia"
        and (owner.kind, str(owner.source_id)) == ("filmtheque", "gma-pinoy-tv-sg")
        and identity == (GMA_PINOY_BACKUP_KIND, GMA_PINOY_BACKUP_ID)
    )
