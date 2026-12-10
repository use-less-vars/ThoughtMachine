"""
One merged vendor list for the workspace vendor picker.

Why this file exists
--------------------
Two read-only sources already describe LLM vendors, and neither alone is a
picker:

* ``llm_providers/vendor_directory.py`` -- 28 hand-checked first-party
  vendors.  Each entry states how its values were established
  (``Evidence``), whether its endpoint is ``fixed`` / a ``template`` that
  needs input from the user / ``unavailable``, the env vars the vendor
  documents, and a protocol that is asserted only where it was established.
* ``llm_providers/model_catalogue.py`` -- the vendored models.dev snapshot:
  329 vendors, an endpoint for 304 of them, and no classification at all.

:func:`build` merges the two into one sorted tuple of :class:`PickerVendor`
rows; :func:`as_row` renders a row as the JSON dict a route can return.

The rules this module is written to
-----------------------------------
* **The directory wins.**  Where both sources name a vendor, the hand-checked
  entry replaces the snapshot row: the directory is what was read at the
  vendor's own documentation, the catalogue is a copy of upstream data.
* **An endpoint class is derived, never guessed.**  No endpoint at all ->
  ``unavailable`` with the reason in ``blocked_reason``; an endpoint carrying
  ``${NAME}`` -> ``template`` with those names in ``placeholders``; anything
  else -> ``fixed``.
* **The catalogue never asserts a protocol.**  Its ``protocol_hint`` is an npm
  package name (``@ai-sdk/openai-compatible``), not a wire protocol, so a
  catalogue-derived row leaves ``protocol`` as ``None`` -- NOT ESTABLISHED.
  ``None`` here never means "the nearest adapter".
* **Nothing is invented.**  A value neither source carries is ``None`` (or an
  empty tuple), and every row names the source it came from (``source``) and
  how its values were established (``evidence``).

Design rules
------------
* Frozen dataclass, stdlib only.
* No I/O at import and no network anywhere.  :func:`build` is pure -- it takes
  both sources as arguments; :func:`vendors` is the only function that reads
  the two live modules.

Typical use::

    from llm_providers.vendor_picker import as_row, get_vendor, vendors

    row = get_vendor("azure")
    payload = [as_row(row) for row in vendors()]
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

from llm_providers import model_catalogue, vendor_directory
from llm_providers.model_catalogue import VendorInfo
from llm_providers.vendor_directory import EndpointClass, Evidence, Protocol, VendorEndpoint

__all__ = [
    "SOURCE_CATALOGUE",
    "SOURCE_DIRECTORY",
    "PickerVendor",
    "as_row",
    "build",
    "get_vendor",
    "vendors",
]

#: ``source`` value for a row that came from the hand-written directory.
SOURCE_DIRECTORY = "directory"
#: ``source`` value for a row that came from the vendored catalogue snapshot.
SOURCE_CATALOGUE = "catalogue"

#: The placeholder shape the directory's templates use, e.g. ``${AZURE_RESOURCE_NAME}``.
_PLACEHOLDER_RE = re.compile(r"\$\{([A-Z0-9_]+)\}")

#: Why a catalogue-only vendor has no endpoint: the snapshot omits it, and the
#: directory (which covers every endpoint-less vendor the catalogue has today)
#: does not know the vendor at all.  A picker must ask the user rather than
#: offer a default.
_NO_ENDPOINT_REASON = (
    "The vendored models.dev catalogue carries no endpoint for this vendor and "
    "the hand-written directory does not cover it.  Ask the user for the base URL."
)


@dataclass(frozen=True)
class PickerVendor:
    """One vendor as a picker needs it, whichever source it came from."""

    #: Stable vendor id, matching the catalogue's id wherever the catalogue
    #: knows the vendor (so the two sources can be cross-checked by id).
    id: str
    #: Human label for a UI.
    label: str
    #: The URL to offer: the base URL for ``fixed``, the template for
    #: ``template``, ``None`` for ``unavailable``.  Never a default for the
    #: last two classes.
    endpoint: str | None
    #: ``${NAME}`` inputs the user must supply; empty unless ``template``.
    placeholders: tuple[str, ...]
    #: How (and whether) the vendor can be expressed as a base URL.
    endpoint_class: EndpointClass
    #: Wire protocol the endpoint speaks; None means NOT ESTABLISHED, never
    #: "the nearest adapter".
    protocol: Protocol | None
    #: Vendor documentation URL; None when neither source has a usable page.
    docs_url: str | None
    #: Env vars the vendor's key may be supplied in.
    key_env_vars: tuple[str, ...]
    #: How the values on this row were established.
    evidence: Evidence
    #: :data:`SOURCE_DIRECTORY` or :data:`SOURCE_CATALOGUE`.
    source: str
    #: Why no base URL can be offered (``unavailable`` only).
    blocked_reason: str | None


def _placeholders_in(endpoint: str | None) -> tuple[str, ...]:
    """Every distinct ``${NAME}`` in *endpoint*, in the order it appears."""
    if not endpoint:
        return ()
    names: list[str] = []
    for name in _PLACEHOLDER_RE.findall(endpoint):
        if name not in names:
            names.append(name)
    return tuple(names)


def _from_directory(entry: VendorEndpoint) -> PickerVendor:
    """Copy a hand-checked directory entry, keeping its class and evidence."""
    if entry.endpoint_class is EndpointClass.FIXED:
        endpoint = entry.base_url
    elif entry.endpoint_class is EndpointClass.TEMPLATE:
        endpoint = entry.url_template
    else:
        endpoint = None
    return PickerVendor(
        id=entry.vendor,
        label=entry.label,
        endpoint=endpoint,
        placeholders=_placeholders_in(endpoint),
        endpoint_class=entry.endpoint_class,
        protocol=entry.protocol,
        docs_url=entry.docs_url,
        key_env_vars=entry.key_env_vars,
        evidence=entry.evidence,
        source=SOURCE_DIRECTORY,
        blocked_reason=entry.blocked_reason,
    )


def _from_catalogue(info: VendorInfo) -> PickerVendor:
    """Derive a picker row from a catalogue vendor entry.

    The catalogue states an endpoint (for most vendors) and an npm package
    name (``protocol_hint``).  It states no wire protocol, so ``protocol``
    stays ``None`` here: ``@ai-sdk/openai-compatible`` is the name of a
    JavaScript package, not evidence of what the endpoint speaks.
    """
    endpoint = info.endpoint
    if endpoint is None:
        return PickerVendor(
            id=info.id,
            label=info.name,
            endpoint=None,
            placeholders=(),
            endpoint_class=EndpointClass.UNAVAILABLE,
            protocol=None,
            docs_url=info.doc,
            key_env_vars=info.key_env_vars,
            evidence=Evidence.CATALOGUE,
            source=SOURCE_CATALOGUE,
            blocked_reason=_NO_ENDPOINT_REASON,
        )
    return PickerVendor(
        id=info.id,
        label=info.name,
        endpoint=endpoint,
        placeholders=_placeholders_in(endpoint),
        endpoint_class=(
            EndpointClass.TEMPLATE if _PLACEHOLDER_RE.search(endpoint) else EndpointClass.FIXED
        ),
        protocol=None,
        docs_url=info.doc,
        key_env_vars=info.key_env_vars,
        evidence=Evidence.CATALOGUE,
        source=SOURCE_CATALOGUE,
        blocked_reason=None,
    )


def build(
    directory: Iterable[VendorEndpoint],
    catalogue: Iterable[VendorInfo],
) -> tuple[PickerVendor, ...]:
    """Merge *catalogue* and *directory* rows into one tuple sorted by id.

    Catalogue rows are laid down first and a directory row for the same id
    then replaces it, so the hand-checked entry is what a picker finally
    shows.  Pure: both sources are arguments, not module state.
    """
    merged: dict[str, PickerVendor] = {}
    for info in catalogue:
        merged[info.id] = _from_catalogue(info)
    for entry in directory:
        merged[entry.vendor] = _from_directory(entry)
    return tuple(merged[vendor_id] for vendor_id in sorted(merged))


def vendors() -> tuple[PickerVendor, ...]:
    """The merged list built from the two live sources, sorted by vendor id."""
    catalogue = (
        info for info in (model_catalogue.get_vendor(v) for v in model_catalogue.vendors())
        if info is not None
    )
    return build(vendor_directory.DIRECTORY, catalogue)


def get_vendor(vendor_id: str) -> PickerVendor | None:
    """The merged row for *vendor_id*, or None when neither source has it.

    Exact match on the vendor id, like the two lookups it merges.  The scan is
    linear because the merged list is rebuilt from the sources on every call
    (there is no cached index to go stale when a source changes).
    """
    for row in vendors():
        if row.id == vendor_id:
            return row
    return None


def as_row(row: PickerVendor) -> dict[str, object]:
    """Render *row* as the JSON-ready dict a route returns."""
    return {
        "id": row.id,
        "label": row.label,
        "endpoint": row.endpoint,
        "placeholders": list(row.placeholders),
        "endpoint_class": row.endpoint_class.value,
        "protocol": row.protocol.value if row.protocol is not None else None,
        "docs_url": row.docs_url,
        "key_env_vars": list(row.key_env_vars),
        "evidence": row.evidence.value,
        "source": row.source,
        "blocked_reason": row.blocked_reason,
    }
