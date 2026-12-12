from __future__ import annotations

from collections import OrderedDict
from datetime import datetime
from typing import Any

from .core.diagnostics import log_ignored_exception
from xml.dom import Node, minidom


RDF_NS = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
XMLNS_NS = "http://www.w3.org/2000/xmlns/"
XML_NS = "http://www.w3.org/XML/1998/namespace"
XMP_NAMESPACE_PREFIXES = {
    RDF_NS: "rdf",
    "http://purl.org/dc/elements/1.1/": "dc",
    "http://ns.adobe.com/xap/1.0/": "xmp",
    "http://ns.adobe.com/pdf/1.3/": "pdf",
    "http://www.aiim.org/pdfa/ns/id/": "pdfaid",
    "http://www.aiim.org/pdfua/ns/id/": "pdfuaid",
    "http://www.npes.org/pdfx/ns/id/": "pdfxid",
    "http://ns.adobe.com/pdfx/1.3/": "pdfx",
    "http://ns.adobe.com/xap/1.0/mm/": "xmpMM",
}


def _xml_name(node: Any) -> str:
    namespace = str(getattr(node, "namespaceURI", "") or "")
    local = str(getattr(node, "localName", "") or "")
    prefix = XMP_NAMESPACE_PREFIXES.get(namespace)
    if prefix and local:
        return f"{prefix}:{local}"
    return str(getattr(node, "nodeName", "") or local)


def _is_rdf(node: Any, local_name: str) -> bool:
    namespace = str(getattr(node, "namespaceURI", "") or "")
    local = str(getattr(node, "localName", "") or "")
    return (namespace == RDF_NS and local == local_name) or str(getattr(node, "nodeName", "")) == f"rdf:{local_name}"


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat(timespec="seconds")
    text = str(value).replace("\r", " ").replace("\n", " ").replace("\t", " ")
    return " ".join(text.split())


def metadata_value(metadata: Any, attribute: str) -> str:
    if metadata is None:
        return ""
    try:
        return _clean_text(getattr(metadata, attribute, None))
    except Exception:
        return ""


def pdf_version(reader: Any) -> str:
    try:
        header = _clean_text(reader.pdf_header)
    except Exception:
        return ""
    if header.upper().startswith("%PDF-"):
        return header[5:]
    return header


def attachment_names(reader: Any) -> list[str]:
    names: list[str] = []
    try:
        for attachment in reader.attachment_list:
            name = _clean_text(getattr(attachment, "name", ""))
            if name:
                names.append(name)
        return names
    except Exception as exc:
        log_ignored_exception("PDF-Anhangsliste konnte nicht gelesen werden", exc)

    try:
        for name, contents in reader.attachments.items():
            clean_name = _clean_text(name)
            count = len(contents) if isinstance(contents, (list, tuple)) else 1
            if clean_name:
                names.extend([clean_name] * max(1, count))
    except Exception as exc:
        log_ignored_exception("PDF-Anhänge konnten im Kompatibilitätsmodus nicht gelesen werden", exc)
    return names


def _xmp_bytes(reader: Any) -> bytes:
    try:
        metadata_stream = reader.root_object.get("/Metadata")
        if metadata_stream is not None:
            if hasattr(metadata_stream, "get_object"):
                metadata_stream = metadata_stream.get_object()
            if hasattr(metadata_stream, "get_data"):
                data = metadata_stream.get_data()
                if isinstance(data, bytes):
                    return data
                if data is not None:
                    return bytes(data)
    except Exception as exc:
        log_ignored_exception("PDF-XMP-Stream konnte nicht gelesen werden", exc)

    try:
        xmp = reader.xmp_metadata
        stream = getattr(xmp, "stream", None)
        if stream is not None and hasattr(stream, "get_data"):
            data = stream.get_data()
            if isinstance(data, bytes):
                return data
            if data is not None:
                return bytes(data)
    except Exception as exc:
        log_ignored_exception("PDF-XMP-Metadaten konnten nicht gelesen werden", exc)
    return b""


def _element_children(node: Node) -> list[Node]:
    return [child for child in node.childNodes if child.nodeType == Node.ELEMENT_NODE]


def _node_text(node: Node) -> str:
    parts: list[str] = []
    for child in node.childNodes:
        if child.nodeType in {Node.TEXT_NODE, Node.CDATA_SECTION_NODE}:
            text = _clean_text(child.nodeValue)
            if text:
                parts.append(text)
        elif child.nodeType == Node.ELEMENT_NODE:
            nested = _node_text(child)
            if nested:
                parts.append(nested)
    return " ".join(parts).strip()


def _resource_value(node: Node) -> str:
    attributes = getattr(node, "attributes", None)
    if attributes is not None:
        for index in range(attributes.length):
            attribute = attributes.item(index)
            if _xml_name(attribute) == "rdf:resource" or str(getattr(attribute, "localName", "")) == "resource":
                return _clean_text(attribute.value)
    return ""


def _add_pair(pairs: OrderedDict[str, list[str]], key: str, value: Any) -> None:
    key = _clean_text(key)
    value_text = _clean_text(value)
    if not key or not value_text:
        return
    values = pairs.setdefault(key, [])
    if value_text not in values:
        values.append(value_text)


def _walk_xmp_property(node: Node, path: str, pairs: OrderedDict[str, list[str]]) -> None:
    children = _element_children(node)
    if not children:
        _add_pair(pairs, path, _resource_value(node) or _node_text(node))
        return

    if len(children) == 1 and any(_is_rdf(children[0], name) for name in ("Alt", "Bag", "Seq")):
        items: list[str] = []
        for li in _element_children(children[0]):
            value = _resource_value(li) or _node_text(li)
            value = _clean_text(value)
            if value and value not in items:
                items.append(value)
        _add_pair(pairs, path, " | ".join(items))
        return

    direct_text = " ".join(
        _clean_text(child.nodeValue)
        for child in node.childNodes
        if child.nodeType in {Node.TEXT_NODE, Node.CDATA_SECTION_NODE} and _clean_text(child.nodeValue)
    ).strip()
    if direct_text:
        _add_pair(pairs, path, direct_text)

    for child in children:
        if any(_is_rdf(child, name) for name in ("Description", "Alt", "Bag", "Seq")):
            for nested in _element_children(child):
                nested_name = path if _is_rdf(nested, "li") else _xml_name(nested)
                nested_path = path if nested_name == path else f"{path}.{nested_name}"
                _walk_xmp_property(nested, nested_path, pairs)
            continue
        _walk_xmp_property(child, f"{path}.{_xml_name(child)}", pairs)


def extract_xmp_pairs(reader: Any) -> tuple[str, dict[str, str]]:
    data = _xmp_bytes(reader)
    if not data:
        return "", {}

    document = minidom.parseString(data)
    pairs: OrderedDict[str, list[str]] = OrderedDict()

    descriptions = document.getElementsByTagNameNS(RDF_NS, "Description")
    if not descriptions:
        descriptions = document.getElementsByTagName("rdf:Description")

    for description in descriptions:
        attributes = getattr(description, "attributes", None)
        if attributes is not None:
            for index in range(attributes.length):
                attribute = attributes.item(index)
                namespace = str(getattr(attribute, "namespaceURI", "") or "")
                name = _xml_name(attribute)
                if namespace in {XMLNS_NS, XML_NS} or name in {"rdf:about", "xmlns", "xml:lang"} or name.startswith("xmlns:"):
                    continue
                _add_pair(pairs, name, attribute.value)
        for child in _element_children(description):
            _walk_xmp_property(child, _xml_name(child), pairs)

    flat = {key: " | ".join(values) for key, values in pairs.items()}
    text = "; ".join(f"{key} = {value}" for key, value in flat.items())
    return text, flat


def _find_pair(pairs: dict[str, str], *names: str) -> str:
    lookup = {key.casefold(): value for key, value in pairs.items()}
    for name in names:
        value = lookup.get(name.casefold())
        if value:
            return value
    for key, value in lookup.items():
        if any(key.endswith("." + name.casefold()) for name in names) and value:
            return value
    return ""


def declared_pdf_standard(reader: Any, xmp_pairs: dict[str, str]) -> str:
    standards: list[str] = []

    part = _find_pair(xmp_pairs, "pdfaid:part")
    conformance = _find_pair(xmp_pairs, "pdfaid:conformance")
    if not part:
        try:
            xmp = reader.xmp_metadata
            part = _clean_text(getattr(xmp, "pdfaid_part", "")) if xmp is not None else ""
            conformance = _clean_text(getattr(xmp, "pdfaid_conformance", "")) if xmp is not None else ""
        except Exception as exc:
            log_ignored_exception("PDF-Standard konnte nicht aus XMP ermittelt werden", exc)
    if part:
        suffix = conformance.lower() if conformance else ""
        standards.append(f"PDF/A-{part}{suffix}")

    ua_part = _find_pair(xmp_pairs, "pdfuaid:part")
    if ua_part:
        standards.append(f"PDF/UA-{ua_part}")

    pdfx = _find_pair(
        xmp_pairs,
        "pdfxid:GTS_PDFXVersion",
        "pdfx:GTS_PDFXVersion",
        "pdfx:GTS_PDFXConformance",
    )
    if pdfx:
        value = _clean_text(pdfx)
        standards.append(value if value.upper().startswith("PDF/X") else f"PDF/X-{value}")

    unique: list[str] = []
    for value in standards:
        if value and value not in unique:
            unique.append(value)
    return "; ".join(unique)


def _resolve_pdf_object(value: Any) -> Any:
    try:
        return value.get_object() if hasattr(value, "get_object") else value
    except Exception:
        return value


def _pdf_operand_has_text(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, (str, bytes, bytearray)):
        try:
            return bool(value.decode("latin-1", errors="ignore").strip()) if isinstance(value, (bytes, bytearray)) else bool(value.strip())
        except Exception:
            return bool(value)
    if isinstance(value, (list, tuple)):
        return any(_pdf_operand_has_text(item) for item in value if not isinstance(item, (int, float)))
    text = _clean_text(value)
    return bool(text) and text not in {"0", "0.0"}


def _resource_dict(resources: Any, key: str) -> Any:
    resources = _resolve_pdf_object(resources)
    if not isinstance(resources, dict):
        return {}
    return _resolve_pdf_object(resources.get(key, {}))


def _font_base_name(resources: Any, font_key: Any) -> str:
    fonts = _resource_dict(resources, "/Font")
    if not isinstance(fonts, dict):
        return ""
    font = _resolve_pdf_object(fonts.get(font_key) or fonts.get(str(font_key)))
    if not isinstance(font, dict):
        return ""
    return _clean_text(font.get("/BaseFont", ""))


def _extgstate_fill_alpha(resources: Any, state_key: Any, default: float) -> float:
    states = _resource_dict(resources, "/ExtGState")
    if not isinstance(states, dict):
        return default
    state = _resolve_pdf_object(states.get(state_key) or states.get(str(state_key)))
    if not isinstance(state, dict):
        return default
    try:
        return float(state.get("/ca", default))
    except Exception:
        return default


def _matrix_determinant(operands: Any) -> float:
    try:
        if len(operands) < 6:
            return 1.0
        a, b, c, d = (float(operands[index]) for index in range(4))
        return abs(a * d - b * c)
    except Exception:
        return 1.0


def _form_matrix_determinant(form: Any) -> float:
    form = _resolve_pdf_object(form)
    if not isinstance(form, dict):
        return 1.0
    matrix = form.get("/Matrix")
    if matrix is None:
        return 1.0
    return _matrix_determinant(matrix)


def _analyse_content_stream(
    reader: Any,
    stream: Any,
    resources: Any,
    page_area: float,
    *,
    inherited_area_scale: float = 1.0,
    active_forms: set[tuple[int, int]] | None = None,
    sequence: list[int] | None = None,
) -> dict[str, Any]:
    from pypdf.generic import ContentStream

    result = {
        "text": False,
        "hidden_text": False,
        "ocr_font_text": False,
        "large_image_sequences": [],
        "text_sequences": [],
    }
    if stream is None:
        return result

    try:
        content = stream if isinstance(stream, ContentStream) else ContentStream(stream, reader)
        operations = content.operations
    except Exception:
        return result

    if active_forms is None:
        active_forms = set()
    if sequence is None:
        sequence = [0]

    render_mode = 0
    font_key: Any = None
    fill_alpha = 1.0
    area_scale = float(inherited_area_scale)
    state_stack: list[tuple[int, Any, float, float]] = []

    for operands, operator in operations:
        sequence[0] += 1
        seq = sequence[0]

        if operator == b"q":
            state_stack.append((render_mode, font_key, fill_alpha, area_scale))
            continue
        if operator == b"Q":
            if state_stack:
                render_mode, font_key, fill_alpha, area_scale = state_stack.pop()
            continue
        if operator == b"cm":
            area_scale *= _matrix_determinant(operands)
            continue
        if operator == b"Tr":
            try:
                render_mode = int(operands[0])
            except Exception:
                render_mode = 0
            continue
        if operator == b"Tf":
            if operands:
                font_key = operands[0]
            continue
        if operator == b"gs":
            if operands:
                fill_alpha = _extgstate_fill_alpha(resources, operands[0], fill_alpha)
            continue

        if operator in {b"Tj", b"TJ", b"'", b'"'}:
            if not _pdf_operand_has_text(operands):
                continue
            result["text"] = True
            result["text_sequences"].append(seq)
            base_font = _font_base_name(resources, font_key).casefold()
            if render_mode in {3, 7} or fill_alpha <= 0.01:
                result["hidden_text"] = True
            if "glyphless" in base_font or "tesseract" in base_font:
                result["ocr_font_text"] = True
            continue

        if operator != b"Do" or not operands:
            continue

        xobjects = _resource_dict(resources, "/XObject")
        if not isinstance(xobjects, dict):
            continue
        xobject = _resolve_pdf_object(xobjects.get(operands[0]) or xobjects.get(str(operands[0])))
        if not isinstance(xobject, dict):
            continue
        subtype = str(xobject.get("/Subtype", ""))

        if subtype == "/Image":
            ratio = max(0.0, area_scale) / max(page_area, 1.0)
            if ratio >= 0.40:
                result["large_image_sequences"].append(seq)
            continue

        if subtype != "/Form":
            continue

        indirect = getattr(xobject, "indirect_reference", None)
        form_key = (int(getattr(indirect, "idnum", id(xobject))), int(getattr(indirect, "generation", 0)))
        if form_key in active_forms:
            continue
        active_forms.add(form_key)
        try:
            form_resources = _resolve_pdf_object(xobject.get("/Resources")) or resources
            nested = _analyse_content_stream(
                reader,
                xobject,
                form_resources,
                page_area,
                inherited_area_scale=area_scale * _form_matrix_determinant(xobject),
                active_forms=active_forms,
                sequence=sequence,
            )
            result["text"] = bool(result["text"] or nested["text"])
            result["hidden_text"] = bool(result["hidden_text"] or nested["hidden_text"])
            result["ocr_font_text"] = bool(result["ocr_font_text"] or nested["ocr_font_text"])
            result["large_image_sequences"].extend(nested["large_image_sequences"])
            result["text_sequences"].extend(nested["text_sequences"])
        finally:
            active_forms.discard(form_key)

    return result


def detect_text_and_ocr_layers(reader: Any) -> tuple[bool, bool]:
    text_layer = False
    ocr_layer = False

    for page in reader.pages:
        try:
            width = abs(float(page.mediabox.right) - float(page.mediabox.left))
            height = abs(float(page.mediabox.top) - float(page.mediabox.bottom))
            page_area = max(width * height, 1.0)
        except Exception:
            page_area = 1.0

        resources = _resolve_pdf_object(page.get("/Resources", {}))
        analysis = _analyse_content_stream(reader, page.get_contents(), resources, page_area)
        page_has_text = bool(analysis["text"])
        text_layer = bool(text_layer or page_has_text)

        large_images = list(analysis["large_image_sequences"])
        if not large_images or not page_has_text:
            continue

        text_before_large_image = False
        if analysis["text_sequences"]:
            first_large_image = min(large_images)
            text_before_large_image = any(seq < first_large_image for seq in analysis["text_sequences"])

        if analysis["hidden_text"] or analysis["ocr_font_text"] or text_before_large_image:
            ocr_layer = True
            break

    return bool(text_layer), bool(ocr_layer)

