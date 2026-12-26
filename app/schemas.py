"""Every conversion option is validated here, against a fixed list or a strict range."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .convert.common import FILTERS, FITS, FORMATS, PALETTES
from .convert.text import ANIMATIONS


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cols: int = Field(120, ge=40, le=400)
    palette: str = "vivid"
    custom_color: str = Field("#3b82f6", pattern=r"^#[0-9a-fA-F]{6}$")
    background: Literal["dark", "light"] = "dark"
    filter: str = "none"
    invert: bool = False
    charset: str = Field("", max_length=40)      # draw with these characters instead of the ramp
    format: str = "original"
    fit: Literal["crop", "pad"] = "crop"
    # text source only
    text: str = Field("", max_length=120)
    animation: str = "typewriter"
    seconds: int = Field(4, ge=2, le=15)

    @field_validator("palette", "filter", "format", "animation", "fit")
    @classmethod
    def known(cls, value, info):
        allowed = {"palette": PALETTES, "filter": FILTERS, "format": FORMATS,
                   "animation": ANIMATIONS, "fit": FITS}[info.field_name]
        if value not in allowed:
            raise ValueError(f"must be one of: {', '.join(allowed)}")
        return value

    @field_validator("charset", "text")
    @classmethod
    def printable(cls, value):
        value = value.replace("\r\n", "\n")
        if any(not (c.isprintable() or c == "\n") for c in value):
            raise ValueError("contains characters that cannot be drawn")
        return value.strip()
