"""User-facing error types shared by the CLI and the web server."""


class ClipperError(Exception):
    """Base class for errors whose message is safe to show to the user."""


class PathError(ClipperError):
    """A configured or requested path is missing, unreadable, or outside the allowed folders."""


class CorruptDemoError(ClipperError):
    """A demo file could not be decompressed or parsed."""


class FfmpegMissingError(ClipperError):
    """ffmpeg is not installed or not on PATH."""


class FaceitError(ClipperError):
    """A FACEIT API call failed (bad key, not found, rate limited, ...)."""


class DemoExpiredError(FaceitError):
    """The demo for a match is no longer available from FACEIT."""
