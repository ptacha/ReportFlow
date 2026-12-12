"""Deterministic one-file-per-row XML flattening, independent of the GUI.

Repeated *groups* retain their indices to preserve the association between
children.  In join mode only repeated text leaves under the same parent are
joined.  All values remain text (including identifiers with leading zeroes).
"""
from __future__ import annotations

from collections import Counter, OrderedDict
from itertools import product
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable
from xml.etree import ElementTree as ET

# A hard resource guard avoids unlimited-width SQLite tables and pathological
# XML input.  ReportFlow reports the issue; it never silently drops columns.
MAX_XML_COLUMNS = 1900
MAX_XML_DEPTH = 4096
_XML_WHITESPACE = ' \t\r\n'
_XML_SPACE_ATTRIBUTE = '{http://www.w3.org/XML/1998/namespace}space'

XmlPart = tuple[str, int]
XmlKey = tuple[XmlPart, ...]


def _local(tag: str) -> str:
    return tag.split('}', 1)[-1] if tag.startswith('{') else tag


def _is_attribute(tag: str) -> bool:
    return tag.startswith('@')


def _qualified_root(root: ET.Element) -> str:
    return str(root.tag)


def flatten_xml(root: ET.Element, *, attributes: bool = False,
                report_progress: Callable[[dict[str, Any]], None] | None = None,
                ) -> tuple[OrderedDict[XmlKey, str], set[tuple[str, ...]]]:
    """Iteratively visit document-order text leaves and optional attributes.

    Each key identifies an occurrence; repeated sibling tags get integer
    indices even if this particular document has only one occurrence.  The
    global schema pass decides which indices are displayed to users.
    """
    values: OrderedDict[XmlKey, str] = OrderedDict()
    repeated: set[tuple[str, ...]] = set()
    stack = [(root, ((str(root.tag), 0),), False)]
    visited = 0
    while stack:
        node, key, inherited_preserve = stack.pop()
        visited += 1
        if report_progress is not None and (visited == 1 or visited % 256 == 0):
            report_progress({'phase': 'flatten_xml', 'xml_nodes': visited, 'work_units': visited})
        if len(key) > MAX_XML_DEPTH:
            raise ValueError(f"XML-Verschachtelung überschreitet {MAX_XML_DEPTH} Ebenen")
        space = node.attrib.get(_XML_SPACE_ATTRIBUTE)
        preserve = space == 'preserve' or (space != 'default' and inherited_preserve)
        if attributes:
            for attr, val in node.attrib.items():
                values[key + (("@" + str(attr), 0),)] = str(val)
        # Tail text belongs after this element in its parent's mixed content.
        # Preserve it separately; otherwise text after a nested tag is lost.
        # Tail whitespace belongs to the parent, so use its xml:space setting.
        # Formatting-only indentation is not a field; payload is never trimmed.
        tail = node.tail or ''
        if tail and (inherited_preserve or tail.strip(_XML_WHITESPACE)):
            values[key + (("#tail", 0),)] = tail
        children = list(node)
        direct = node.text or ''
        if not children:
            # Even whitespace-only leaves contain source data for later audit
            # or conversion. ElementTree has already decoded entities/CDATA.
            values[key] = direct
        elif direct and (preserve or direct.strip(_XML_WHITESPACE)):
            # Mixed text is not silently discarded or duplicated as itertext().
            values[key + (("#text", 0),)] = direct
        frequencies = Counter(str(child.tag) for child in children)
        for tag, count in frequencies.items():
            if count > 1:
                repeated.add(tuple(part for part, _index in key) + (tag,))
        indices: dict[str, int] = {}
        entries: list[tuple[ET.Element, XmlKey, bool]] = []
        for child in children:
            tag = str(child.tag)
            index = indices.get(tag, 0)
            indices[tag] = index + 1
            entries.append((child, key + ((tag, index),), preserve))
        stack.extend(reversed(entries))
        if len(values) > MAX_XML_COLUMNS * 5:
            raise ValueError("XML enthält zu viele Felder (Ressourcenschutz)")
    if report_progress is not None:
        report_progress({'phase': 'flatten_xml', 'xml_nodes': visited, 'work_units': visited})
    return values, repeated


def _flatten_key(key: XmlKey, repeats: set[tuple[str, ...]], mode: str) -> XmlKey:
    result: list[XmlPart] = []
    for level, (name, index) in enumerate(key):
        chain = tuple(part for part, _ in key[:level + 1])
        if chain in repeats:
            if mode == 'join' and level == len(key) - 1 and not _is_attribute(name) and name != '#text':
                index = -1  # collapsed only at leaf level
            else:
                index = index
        else:
            index = -1
        result.append((name, index))
    return tuple(result)


def _display_key(key: XmlKey) -> str:
    return '.'.join((('@' + _local(tag[1:])) if tag.startswith('@') else (_local(tag) if tag != '#text' else '#text'))
                    + (f'[{i}]' if i >= 0 else '') for tag, i in key)


def common_prefix_options(names: Iterable[str]) -> list[str]:
    """Prefixes that are common to *all* fields without deleting a leaf."""
    labels = [str(name) for name in names if name]
    if not labels:
        return []
    split = [label.split('.') for label in labels]
    options: list[str] = []
    for depth in range(1, min(len(parts) - 1 for parts in split) + 1):
        parts = split[0][:depth]
        if all(other[:depth] == parts for other in split):
            options.append('.'.join(parts))
        else:
            break
    return options


def shorten_prefix(label: str, prefix: str) -> str:
    if prefix and label.startswith(prefix + '.'):
        return label[len(prefix) + 1:]
    return label


@dataclass
class XmlStructure:
    root_tag: str = ''
    base_fields: set[tuple[str, ...]] = field(default_factory=set)
    keys: OrderedDict[XmlKey, None] = field(default_factory=OrderedDict)
    repeats: set[tuple[str, ...]] = field(default_factory=set)
    reserved_names: set[str] = field(default_factory=set)

    def to_contract(self) -> dict[str, Any]:
        """Persist qualified paths and occurrences, rather than ambiguous labels.

        The editor's structure is also the baseline for subsequent runs. Keeping
        its paths preserves indexed columns when an optional occurrence is absent
        and keeps namespace suffixes tied to the same XML fields.
        """
        return {
            'root_tag': self.root_tag,
            'base_fields': [list(path) for path in sorted(self.base_fields)],
            'keys': [[[name, index] for name, index in key] for key in self.keys],
            'repeats': [list(path) for path in sorted(self.repeats)],
            'reserved_names': sorted(self.reserved_names),
        }

    @classmethod
    def from_contract(cls, contract: dict[str, Any]) -> XmlStructure:
        """Restore a bounded schema snapshot saved by the XML editor."""
        invalid = 'Gespeicherte XML-Struktur ist ungültig. XML-Struktur erneut ermitteln'
        if not isinstance(contract, dict) or not isinstance(contract.get('root_tag'), str):
            raise ValueError(invalid)

        def paths(value: Any) -> set[tuple[str, ...]]:
            if not isinstance(value, list) or len(value) > MAX_XML_COLUMNS * 5:
                raise ValueError(invalid)
            result: set[tuple[str, ...]] = set()
            for path in value:
                if (not isinstance(path, list) or not 1 <= len(path) <= MAX_XML_DEPTH
                        or any(not isinstance(name, str) or not name for name in path)):
                    raise ValueError(invalid)
                result.add(tuple(path))
            return result

        entries = contract.get('keys')
        if not isinstance(entries, list) or len(entries) > MAX_XML_COLUMNS * 5:
            raise ValueError(invalid)
        keys: OrderedDict[XmlKey, None] = OrderedDict()
        for entry in entries:
            if not isinstance(entry, list) or not 1 <= len(entry) <= MAX_XML_DEPTH:
                raise ValueError(invalid)
            key: list[XmlPart] = []
            for part in entry:
                if (not isinstance(part, list) or len(part) != 2
                        or not isinstance(part[0], str) or not part[0]
                        or type(part[1]) is not int or part[1] < 0
                        or part[1] >= MAX_XML_COLUMNS * 5):
                    raise ValueError(invalid)
                key.append((part[0], part[1]))
            keys[tuple(key)] = None
        reserved = contract.get('reserved_names', [])
        if (not isinstance(reserved, list) or len(reserved) > MAX_XML_COLUMNS
                or any(not isinstance(name, str) or not name for name in reserved)):
            raise ValueError(invalid)
        return cls(contract['root_tag'], paths(contract.get('base_fields')), keys,
                   paths(contract.get('repeats')), set(reserved))

    def common_prefix_options(self, *, mode: str = 'separate') -> list[str]:
        """Offer only real XML element boundaries, including tags with dots."""
        keys = [_flatten_key(key, self.repeats, mode) for key in self.keys]
        if not keys:
            return []
        options: list[str] = []
        for depth in range(1, min(len(key) for key in keys)):
            prefix = keys[0][:depth]
            if not all(key[:depth] == prefix for key in keys):
                break
            options.append(_display_key(prefix))
        return options

    def accepts(self, root: ET.Element, fields: dict[XmlKey, str], *, strict: bool) -> str:
        if not strict or not self.root_tag:
            return ''
        if _qualified_root(root) != self.root_tag:
            return f"Abweichendes Wurzelelement: {_local(str(root.tag))} statt {_local(self.root_tag)}"
        observed = {tuple(part for part, _i in key) for key in fields}
        if self.base_fields and not self.base_fields.intersection(observed):
            return "Abweichende XML-Struktur: keine gemeinsamen Datenfelder"
        return ''

    def add(self, root: ET.Element, fields: dict[XmlKey, str], repeats: set[tuple[str, ...]]) -> None:
        if not self.root_tag:
            self.root_tag = _qualified_root(root)
            self.base_fields = {tuple(part for part, _i in key) for key in fields}
        self.repeats.update(repeats)
        self.keys.update((key, None) for key in fields)
        if len(self.keys) > MAX_XML_COLUMNS * 5:
            raise ValueError("XML-Dateien enthalten zu viele Felder (Ressourcenschutz)")

    def layout(self, *, mode: str = 'separate', prefix: str = '') -> tuple[list[str], dict[XmlKey, str]]:
        """Return output columns and a source-occurrence-to-output map."""
        if mode not in ('separate', 'join'):
            raise ValueError("Unbekannter Modus für mehrfach vorkommende XML-Elemente")
        derived: OrderedDict[XmlKey, None] = OrderedDict()
        patterns: OrderedDict[tuple[str, ...], list[XmlKey]] = OrderedDict()
        occurrence_maximum: dict[tuple[str, ...], int] = {}
        for key in self.keys:
            normalized = _flatten_key(key, self.repeats, mode)
            derived[normalized] = None
            pattern = tuple(name for name, _ in normalized)
            patterns.setdefault(pattern, []).append(normalized)
            # An occurrence can exist without this particular leaf. Derive
            # group bounds from every field below the qualified group path.
            for level, (_name, index) in enumerate(normalized):
                if index >= 0:
                    path = pattern[:level + 1]
                    occurrence_maximum[path] = max(occurrence_maximum.get(path, -1), index)
        # If one repeated group has the field but another group occurrence
        # misses it, that group's column must still exist as an empty value.
        # Build the union of per-position subfields, never misalign ID/Value.
        complete: OrderedDict[XmlKey, None] = OrderedDict(derived)
        for pattern, observed in patterns.items():
            indexes = []
            for level in range(len(pattern)):
                maximum = max(key[level][1] for key in observed)
                if maximum >= 0:
                    maximum = occurrence_maximum[pattern[:level + 1]]
                indexes.append(range(maximum + 1) if maximum >= 0 else (-1,))
            combinations = 1
            for options in indexes:
                combinations *= len(options)
            if combinations > MAX_XML_COLUMNS or len(complete) + combinations > MAX_XML_COLUMNS * 2:
                raise ValueError(f"XML-Struktur überschreitet {MAX_XML_COLUMNS} Spalten")
            for index_tuple in product(*indexes):
                complete[tuple(zip(pattern, index_tuple))] = None
        derived = complete
        # Namespace collisions must not lose any field or masquerade as the
        # same attribute.  Assign stable suffixes for distinct qualified keys.
        # Metadata labels already selected downstream keep their role even if
        # a later XML file introduces a tag with the same visible name.
        reserved = {name.casefold() for name in self.reserved_names}
        used: set[str] = set(reserved)
        names: dict[XmlKey, str] = {}
        for key in derived:
            original = _display_key(key)
            name = shorten_prefix(original, prefix)
            if not name:
                name = original
            # Provenance fields belong to ReportFlow itself.  A user XML tag
            # must never overwrite one after trimming the common root.
            if name.casefold().startswith('__reportflow_herkunft_'):
                name = 'XML_' + name
            if name.casefold() in reserved:
                name = 'XML_' + name
            stem = name
            number = 2
            while name.casefold() in used:
                name = f'{stem}_{number}'
                number += 1
            used.add(name.casefold())
            names[key] = name
        if len(names) > MAX_XML_COLUMNS:
            raise ValueError(f"XML-Struktur erzeugt {len(names)} Spalten; maximal {MAX_XML_COLUMNS} unterstützt")
        mapping = {key: names[_flatten_key(key, self.repeats, mode)] for key in self.keys}
        return list(names.values()), mapping

    def path_labels(self, *, mode: str = 'separate') -> list[str]:
        cols, _ = self.layout(mode=mode)
        return cols


def flattened_row(
    fields: dict[XmlKey, str], structure: XmlStructure, *, mode: str = 'separate', prefix: str = '',
    separator: str = '; ', missing: str = '',
    layout: tuple[list[str], dict[XmlKey, str]] | None = None,
) -> dict[str, str]:
    # The execution engine supplies a precomputed layout: calculating it for
    # every row would be quadratic in the number of files and columns.
    names, mapping = layout if layout is not None else structure.layout(mode=mode, prefix=prefix)
    result: dict[str, str] = {}
    for key, value in fields.items():
        # Unlisted occurrences are a changing-source error, not a silent loss.
        if key not in mapping:
            raise ValueError("XML-Struktur hat sich während des Lesens geändert")
        column = mapping[key]
        if column in result:
            result[column] += separator + value
        else:
            result[column] = value
    return {column: result.get(column, missing) for column in names}
