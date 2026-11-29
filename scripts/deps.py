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

DEFAULT_REGISTRY = {
    "cinemaone": ChannelOwner("cinemaone", "epgpw", "492842"),
    "gmapinoytv_asia": ChannelOwner("gmapinoytv_asia", "ontvtonight", "69027006", "https://www.ontvtonight.com/guide/listings/channel/69027006/gma-pinoy-tv-east.html", 4),
    "tfc": ChannelOwner("tfc", "epgpw", "474984"),
    "kapatid_tv5": ChannelOwner("kapatid_tv5", "epgpw", "464818"),
    "pbo": ChannelOwner("pbo", "clickthecity", "142", "https://www.clickthecity.com/tv/channels/pbo"),
    "kapamilya_channel": ChannelOwner("kapamilya_channel", "clickthecity", "184", "https://www.clickthecity.com/tv/channels/kapamilya-channel"),
    "solar_flix": ChannelOwner("solar_flix", "clickthecity", "137", "https://www.clickthecity.com/tv/channels/solar-flix"),
    "viva_cinema": ChannelOwner("viva_cinema", "clickthecity", "155", "https://www.clickthecity.com/tv/channels/viva-cinema"),
    "gma": ChannelOwner("gma", "clickthecity", "2", "https://www.clickthecity.com/tv/channels/gma"),
    "gtv": ChannelOwner("gtv", "clickthecity", "143", "https://www.clickthecity.com/tv/channels/gtv", 4),
    "tv5": ChannelOwner("tv5", "clickthecity", "0", "https://www.clickthecity.com/tv/channels/tv5", 4, False),
    "jeepney_tv": ChannelOwner("jeepney_tv", "clickthecity", "0", "https://www.clickthecity.com/tv/channels/jeepney-tv", 4, False),
    "anc_singapore": ChannelOwner("anc_singapore", "clickthecity", "0", "https://www.clickthecity.com/tv/channels/anc", 4, False),
    "gma_news_tv_410428": ChannelOwner("gma_news_tv_410428", "combined_ph", "491164"),
    "gma_life_tv_410427": ChannelOwner("gma_life_tv_410427", "combined_ph", "491154"),
}

def validate_registry(registry):
    seen = set()
    for key, owner in registry.items():
        if key != owner.channel_id:
            raise ValueError(f"registry key {key!r} does not match channel {owner.channel_id!r}")
        if owner.channel_id in seen:
            raise ValueError(f"multiple source owners configured for {owner.channel_id}")
        if owner.kind not in {"epgpw", "clickthecity", "combined_ph", "ontvtonight"}:
            raise ValueError(f"unsupported source kind {owner.kind!r} for {owner.channel_id}")
        if not owner.source_id:
            raise ValueError(f"missing source id for {owner.channel_id}")
        if owner.kind in {"clickthecity", "ontvtonight"} and not owner.url:
            raise ValueError(f"missing source URL for {owner.channel_id} ({owner.kind})")
        seen.add(owner.channel_id)
    return registry

validate_registry(DEFAULT_REGISTRY)


def required_channel_ids(registry=DEFAULT_REGISTRY):
    """Return targets whose configured owner is verified and mandatory."""
    return {key for key, owner in registry.items() if owner.required}


def is_placeholder_owner(owner):
    """True when the source ID is a known placeholder rather than a verified ID."""
    return owner.source_id.strip() in {"", "0"}
