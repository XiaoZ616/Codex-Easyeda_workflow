"""文件名称：snapshot.py
功能说明：统一原始 API 数据、器件引脚网表与来源引用，校验并原子发布快照。
主要输入：官方单页采集结果、目录、工程身份及本机数据目录。
主要输出：版本 2 双层快照与经过完整性校验的读取结果。
外部依赖：Python 标准库。
副作用：写入临时文件、同步磁盘并发布独立快照；读取快照文件。
"""
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import tempfile
import uuid


RULE_COLLECTIONS = ("layers", "copperLayers", "physicalStack", "ruleConfiguration", "netRules",
                    "regionRules", "drc")


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def normalize_page(kind, document, raw):
    """内部引用包含图种及页面，位号仅供显示；官方网表独立保留供映射复核。"""
    page_id = kind + "/" + document["uuid"]
    page = {"id": page_id, "kind": kind, "document": document, "raw": raw,
            "components": [], "pins": [], "nets": [], "mapping_issues": []}
    netlist = (raw.get("netlist") or {}).get("components", {})
    errors = raw.setdefault("errors", [])
    if raw.get("components") is None or raw.get("netlist") is None:
        if not errors:
            errors.append({"operation": "core_data", "message": "缺少器件或网表，请检查接口返回。"})
    by_unique = defaultdict(list)
    for component in raw.get("components") or []:
        by_unique[component.get("uniqueId")].append(component)
    used = set()
    members = defaultdict(list)
    for component in raw.get("components") or []:
        internal = component["primitiveId"]
        unique = component.get("uniqueId")
        cid = page_id + "/component/" + internal
        entry = netlist.get(unique) if unique else None
        group = by_unique[unique]
        units = {item.get("subPartName") for item in group}
        multipart = (len(group) > 1 and all(units) and len(units) == len(group)
                     and len({item.get("designator") for item in group}) == 1)
        ambiguous = entry is not None and len(group) > 1 and not multipart
        if ambiguous:
            page["mapping_issues"].append({"component_id": cid, "reason": "duplicate_unique_id"})
            entry = None
        if entry is not None:
            used.add(unique)
        properties = component.get("otherProperty") or {}
        page["components"].append({
            "id": cid, "internal_id": internal, "unique_id": unique,
            "designator": component.get("designator"),
            "component_type": component.get("componentType", "pcb_component"),
            "model": component.get("manufacturerId"), "value": properties.get("Value"),
            "properties": properties, "netlist_properties": (entry or {}).get("props", {}),
            "netlist_component_key": unique if entry is not None else None,
            "mapping_status": "ambiguous" if ambiguous else
                              "matched" if entry is not None else "unresolved",
            "source": {"collection": "components", "primitive_id": internal}})
        pins = raw.get("componentPins", {}).get(internal)
        if pins is None and not any(e.get("object") == "pins:" + internal for e in errors):
            errors.append({"operation": "componentPins", "object": internal, "message": "缺少引脚数据，请复核图元。"})
        for pin in pins or []:
            number = str(pin.get("pinNumber", pin.get("padNumber", "")))
            mapped = (entry or {}).get("pinInfoMap", {}).get(number)
            # PCB pad.net 是直接来源。原理图使用官方网表，空网名仍缺少拓扑证明。
            net = pin.get("net") if kind == "pcb" else (mapped or {}).get("net")
            state = "explicit_nc" if pin.get("noConnected") is True else "unknown"
            if state != "explicit_nc" and isinstance(net, str) and net:
                state = "connected"
            if state == "unknown" and kind == "pcb" and net == "" and (mapped or {}).get("net") == "":
                # 两个来源均明确给出空网络，仅确认逻辑上未分配网络。
                state = "unconnected"
            if mapped and ((kind == "pcb" and net != mapped.get("net")) or (state == "explicit_nc" and net)):
                page["mapping_issues"].append({"component_id": cid, "number": number, "reason": "net_conflict"})
                state = "unknown"
            pid = cid + "/pin/" + str(pin["primitiveId"])
            net_id = page_id + "/net/" + net if state == "connected" else None
            page["pins"].append({
                "id": pid, "internal_id": pin["primitiveId"], "component_id": cid,
                "number": number, "name": pin.get("pinName", (mapped or {}).get("name")),
                "type": pin.get("pinType"), "connection_state": state,
                "net_id": net_id, "observed_net": net,
                "source": {"collection": "componentPins", "component": internal,
                           "primitive_id": pin["primitiveId"], "netlist_pin_number": number},
                "raw": pin})
            if net_id:
                members[net].append(pid)
    standalone = defaultdict(list)
    component_pad_ids = {pin["internal_id"] for pin in page["pins"]}
    page["standalone_pads"] = []
    for pad in (raw.get("geometry") or {}).get("Pad") or []:
        if pad["primitiveId"] in component_pad_ids or pad.get("parentComponentPrimitiveId"):
            continue
        if any(e.get("object", "").startswith("pins:") or e.get("object") == "components" for e in errors):
            continue
        pad_id = page_id + "/pad/" + pad["primitiveId"]
        page["standalone_pads"].append({"id": pad_id, "raw": pad})
        if pad.get("net"):
            standalone[pad["net"]].append(pad_id)
    official = defaultdict(list)
    for key, entry in netlist.items():
        if key not in used:
            page["mapping_issues"].append({"netlist_component_key": key, "reason": "no_primitive_match"})
        for number, pin in entry.get("pinInfoMap", {}).items():
            if pin.get("net"):
                official[pin["net"]].append({"component_key": key, "pin_key": number})
    names = set(members) | set(official) | set(standalone)
    for item in raw.get("nets") or []:
        name = item.get("net") if isinstance(item, dict) else item
        if isinstance(name, str) and name:
            names.add(name)
    page["nets"] = [{"id": page_id + "/net/" + name, "name": name,
                     "pin_ids": members[name], "netlist_members": official[name],
                     "standalone_pad_ids": standalone[name], "source": "raw.netlist + componentPins + geometry.Pad + nets"}
                    for name in sorted(names)]
    page["status"] = "partial" if raw.get("errors") else "complete"
    return page


def validate(snapshot):
    """校验结构、页覆盖和引用闭合。电气判断由原始 DRC 及后续审查提供。"""
    version = snapshot.get("format_version")
    if version not in (1, 2):
        raise ValueError("快照版本不支持，请使用版本 1 或版本 2 数据。")
    uuid.UUID(snapshot["snapshot_id"])
    expected = set(snapshot["expected_pages"])
    pages = snapshot["pages"]
    collected = [p["id"] for p in pages]
    if len(collected) != len(set(collected)) or not set(collected) <= expected:
        raise ValueError("快照页面重复或越出目录，请重新采集。")
    if set(snapshot["missing_pages"]) != expected - set(collected):
        raise ValueError("快照缺失页面清单不一致，请重新采集。")
    if version == 2:
        checksum = snapshot["evidence_sha256"]
        if not isinstance(checksum, str) or len(checksum) != 64 or any(c not in "0123456789abcdef" for c in checksum):
            raise ValueError("原始证据摘要无效。")
    all_ids = set()
    for page in pages:
        raw = page["raw"] if version == 1 else page
        project = snapshot["project"]["uuid"]
        if (raw["document"]["parentProjectUuid"] != project or
                page["id"] != page["kind"] + "/" + raw["document"]["uuid"] or
                (raw.get("netlist") is not None and raw["netlist"].get("projectId") != project)):
            raise ValueError("页面或网表工程身份不一致，请重新采集。")
        components = {c["id"] for c in page["components"]}
        nets = {n["id"] for n in page["nets"]}
        pads = {pad["id"] for pad in page.get("standalone_pads", [])}
        for collection in (page["components"], page["pins"], page["nets"], page.get("standalone_pads", [])):
            for item in collection:
                if item["id"] in all_ids:
                    raise ValueError("快照内部 ID 重复，请检查官方数据。")
                all_ids.add(item["id"])
        expected_members = defaultdict(set)
        for pin in page["pins"]:
            if pin["component_id"] not in components or pin["connection_state"] not in (
                    "connected", "unconnected", "explicit_nc", "unknown"):
                raise ValueError("引脚归属或连接状态无效，请重新采集。")
            if (pin["net_id"] is not None) != (pin["connection_state"] == "connected"):
                raise ValueError("引脚状态和网络不一致。")
            if pin["net_id"] is not None and pin["net_id"] not in nets:
                raise ValueError("引脚网络引用失效，请重新采集。")
            expected_members[pin["net_id"]].add(pin["id"])
        for net in page["nets"]:
            if (set(net["pin_ids"]) != expected_members[net["id"]] or
                    not set(net.get("standalone_pad_ids", [])) <= pads):
                raise ValueError("网络成员引用失效，请重新采集。")
    partial = bool(snapshot["errors"] or snapshot["missing_pages"] or
                   any(p["status"] != "complete" for p in pages))
    if snapshot["status"] != ("partial" if partial else "complete"):
        raise ValueError("快照完整性状态与错误清单不一致。")


def load_snapshot(directory: Path, snapshot_id: str):
    uuid.UUID(snapshot_id)
    root = directory.resolve()
    path = root / (snapshot_id + ".json")
    if root != directory.absolute() or path.resolve() != path:
        raise ValueError("快照路径越界，请核对 ID。")
    envelope = json.loads(path.read_text(encoding="utf-8"))
    value = envelope["snapshot"]
    if envelope["sha256"] != digest(value) or value["snapshot_id"] != snapshot_id:
        raise ValueError("快照摘要或身份不匹配，请保留文件并重新采集。")
    validate(value)
    return value


def load_analysis(data_directory: Path, snapshot_id: str):
    """Read the published analysis, falling back only if this is a legacy snapshot."""
    directory = data_directory / "analysis"
    try:
        return load_snapshot(directory, snapshot_id)
    except FileNotFoundError:
        return load_snapshot(data_directory / "snapshots", snapshot_id)


def geometry_group(page, primitive_type):
    if "geometry_groups" in page:
        return page["geometry_groups"].get(primitive_type, {"status": "not_found", "items": []})
    raw = page.get("raw", page)
    values = (raw.get("geometry") or {}).get(primitive_type)
    source = raw.get("sources", {}).get(primitive_type)
    if values is None and source is None:
        status = "not_found"
    elif values is None or source and source.get("status") == "failed":
        status = "unavailable"
    else:
        status = "ok"
    group = {"status": status, "items": values or [], "source": source}
    if status != "not_found":
        group["source_refs"] = [{"page_id": page["id"], "collection": "geometry",
                                 "primitive_type": primitive_type}]
    return group


def rule_items(page):
    if "rule_items" in page:
        return page["rule_items"]
    raw = page.get("raw", page)
    sources = raw.get("sources", {})
    items = []
    for name in RULE_COLLECTIONS:
        value = raw.get(name)
        source = sources.get(name)
        state = "unavailable" if value is None else "empty" if value == [] else "ok"
        indexed = isinstance(value, list) and bool(value)
        for index, entry in enumerate(value if indexed else [value]):
            refs = []
            if name in raw or source is not None:
                ref = {"page_id": page["id"], "collection": name}
                if indexed:
                    ref["index"] = index
                refs.append(ref)
            items.append({"name": name, "value": entry, "source": source, "source_refs": refs,
                          "index": index, "availability": state})
    return items


def netlist_component_count(page):
    if "netlist_component_count" in page:
        return page["netlist_component_count"]
    return len((page.get("raw", page).get("netlist") or {}).get("components", {}))


def unmatched_netlist_components(page):
    if "unmatched_netlist_components" in page:
        return page["unmatched_netlist_components"]
    netlist = (page.get("raw", page).get("netlist") or {}).get("components", {})
    matched = {component.get("netlist_component_key") for component in page["components"]}
    # The existing local cross-board command displays only unmatched PCB entries with a designator.
    return {key: item for key, item in netlist.items()
            if key not in matched and str((item.get("props") or {}).get("Designator", ""))}


def separate_layers(snapshot, captured_pages):
    """Build independent payloads with a shared snapshot identity."""
    validate(snapshot)
    catalogs = ("catalog_start", "catalog_end")
    evidence = {"format_version": 2, "snapshot_id": snapshot["snapshot_id"],
                "project": snapshot["project"], "pages": captured_pages,
                **{key: snapshot[key] for key in catalogs if key in snapshot}}
    pages = []
    for page in snapshot["pages"]:
        derived = {key: value for key, value in page.items() if key != "raw"}
        raw = page["raw"]
        # The catalog can omit the project UUID. The active document supplies it.
        derived["document"] = {**page["document"], "parentProjectUuid": raw["document"]["parentProjectUuid"]}
        primitive_types = set(raw.get("geometry") or {})
        primitive_types.update(name for name, source in raw.get("sources", {}).items()
                               if name != "components" and "_Primitive" in source.get("api", "")
                               and source["api"].endswith(".getAll"))
        derived.update(geometry_groups={name: geometry_group(page, name) for name in sorted(primitive_types)},
                       rule_items=rule_items(page), errors=raw.get("errors", []),
                       netlist_component_count=netlist_component_count(page))
        if page["kind"] == "pcb":
            derived["unmatched_netlist_components"] = unmatched_netlist_components(page)
        components = {item["id"]: item for item in derived["components"]}
        derived["components"] = []
        for component in components.values():
            refs = [{"page_id": page["id"], "collection": "components", "primitive_id": component["internal_id"]}]
            if component["netlist_component_key"] is not None:
                refs.append({"page_id": page["id"], "collection": "netlist",
                             "component_key": component["netlist_component_key"]})
            derived["components"].append({**component, "source_refs": refs})
        derived["pins"] = []
        netlist_components = (raw.get("netlist") or {}).get("components", {})
        for pin in page["pins"]:
            source = pin["source"]
            refs = [{"page_id": page["id"], "collection": "componentPins", "component_primitive_id": source["component"],
                     "primitive_id": source["primitive_id"]}]
            key = components[pin["component_id"]]["netlist_component_key"]
            pin_key = source["netlist_pin_number"]
            if key is not None and pin_key in netlist_components[key].get("pinInfoMap", {}):
                refs.append({"page_id": page["id"], "collection": "netlist", "component_key": key, "pin_key": pin_key})
            derived["pins"].append({**pin, "source_refs": refs})
        derived["standalone_pads"] = [
            {**pad, "source_refs": [{"page_id": page["id"], "collection": "geometry", "primitive_type": "Pad",
                                     "primitive_id": pad["raw"]["primitiveId"]}]}
            for pad in page.get("standalone_pads", [])
        ]
        pin_refs = {pin["id"]: pin["source_refs"][0] for pin in derived["pins"]}
        pad_refs = {pad["id"]: pad["source_refs"][0] for pad in derived["standalone_pads"]}
        net_names = {item.get("net") if isinstance(item, dict) else item for item in raw.get("nets") or []}
        derived["nets"] = []
        for net in page["nets"]:
            refs = [{"page_id": page["id"], "collection": "netlist", **member}
                    for member in net.get("netlist_members", [])]
            refs.extend(pin_refs[identity] for identity in net["pin_ids"])
            refs.extend(pad_refs[identity] for identity in net.get("standalone_pad_ids", []))
            if net["name"] in net_names:
                refs.append({"page_id": page["id"], "collection": "nets", "name": net["name"]})
            derived["nets"].append({**net, "source_refs": refs})
        pages.append(derived)
    analysis = {key: value for key, value in snapshot.items() if key not in catalogs}
    analysis.update(format_version=2, pages=pages, evidence_sha256=digest(evidence))
    return evidence, analysis


def publish_layers(data_directory: Path, evidence, analysis):
    validate(analysis)
    if evidence["snapshot_id"] != analysis["snapshot_id"] or digest(evidence) != analysis["evidence_sha256"]:
        raise ValueError("原始证据与语义快照身份或摘要不匹配。")
    identity = analysis["snapshot_id"]
    evidence_path = _publish_file(data_directory / "evidence", identity,
                                  {"sha256": analysis["evidence_sha256"], "evidence": evidence})
    try:
        # Analysis is the commit point. A crash before this step leaves only unlisted evidence.
        return publish(data_directory / "analysis", analysis)
    except (OSError, ValueError):
        evidence_path.unlink(missing_ok=True)
        raise


def publish(directory: Path, snapshot):
    validate(snapshot)
    return _publish_file(directory, snapshot["snapshot_id"],
                         {"sha256": digest(snapshot), "snapshot": snapshot})


def _publish_file(directory, identity, content):
    if directory.resolve() != directory.absolute():
        raise ValueError("快照目录被链接重定向，请检查数据目录。")
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / (identity + ".json")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory,
                                         prefix=".pending-", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(content, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        reread = json.loads(temporary.read_text(encoding="utf-8"))
        if reread != content:
            raise ValueError("临时快照校验失败，请检查磁盘。")
        if os.name == "nt":
            # Windows 同目录重命名拒绝覆盖已有快照，且无需沙箱的硬链接权限。
            os.rename(temporary, destination)
        else:
            os.link(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return destination
