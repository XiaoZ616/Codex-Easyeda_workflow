"""文件名称：query.py
功能说明：在固定快照内查询器件、引脚、网络、规则、几何和跨板映射。
主要输入：已校验快照、页面选择器、字段、过滤器与分页参数。
主要输出：含快照身份、匹配数量、分页及不完整信息的 JSON 结果。
外部依赖：Python 标准库与 snapshot.py。
副作用：只读取内存快照，不调用 EDA 或写文件。
"""
from pathlib import Path
from .capture import snapshot_info
from .snapshot import geometry_group, load_analysis, rule_items, unmatched_netlist_components, validate


DEFAULT_FIELDS = ("id", "internal_id", "unique_id", "designator", "model", "value",
                  "properties", "mapping_status", "component_id", "number", "name", "type",
                  "connection_state", "net_id", "observed_net", "page_id", "pin_count",
                  "members", "standalone_pads", "kind", "netlist_members", "pin_ids",
                  "standalone_pad_ids", "geometry_type", "source_refs")


class QueryError(ValueError):
    """快照、定位器、字段或分页参数错误。"""


class SnapshotQuery:
    def __init__(self, snapshot):
        validate(snapshot)
        self.snapshot = snapshot

    @classmethod
    def from_directory(cls, directory: Path, snapshot_id: str):
        return cls(load_analysis(directory, snapshot_id))

    def _page(self, selector):
        if not selector:
            raise QueryError("请提供页面 ID、UUID 或唯一页面名称。")
        candidates = [p for p in self.snapshot["pages"]
                      if selector in (p["id"], p["document"]["uuid"], p["document"].get("name"))]
        if not candidates:
            raise QueryError("页面未找到，请使用快照中的页面 ID 或 UUID。")
        if len(candidates) > 1:
            raise QueryError("页面定位有歧义，请改用包含图种的完整页面 ID。")
        return candidates[0]

    def _result(self, kind, selector, items, offset=0, limit=100, fields=None, total=None,
                status="ok", extra=None, full_items=False):
        self._validate_page_args(offset, limit)
        selected = tuple(fields or DEFAULT_FIELDS)
        available = set().union(*(item.keys() for item in items)) if items else set()
        bad = set(selected) - set(DEFAULT_FIELDS) - {
            "netlist_properties", "source", "raw", "component_pins", "netlist_component_key",
            "netlist_component", "matching_standalone_pads"} - available
        if bad and not full_items:
            raise QueryError("未知字段：" + ", ".join(sorted(bad)))
        page_items = items[offset:offset + limit]
        values = []
        for value in page_items:
            if full_items:
                values.append(value)
                continue
            row = {key: value[key] for key in selected if key in value}
            for field in ("component_pins", "members", "standalone_pads"):
                if field in row and isinstance(row[field], list):
                    row[field] = [{key: item[key] for key in selected if key in item}
                                  for item in row[field]]
            values.append(row)
        count = len(items) if total is None else total
        result = {"snapshot_id": self.snapshot["snapshot_id"], "kind": kind,
                  "selector": selector, "status": status, "matched_count": count,
                  "returned_count": len(values), "offset": offset, "limit": limit,
                  "has_more": offset + len(values) < count, "items": values,
                  "incomplete": self.snapshot["status"] != "complete",
                  "snapshot_errors": self.snapshot["errors"]}
        if extra:
            result.update(extra)
        result["snapshot_status"] = self.snapshot["status"]
        result["missing_pages"] = self.snapshot["missing_pages"]
        return result

    def info(self):
        """保留采集摘要的字段和类型，并补充页面身份与映射明细。"""
        result = snapshot_info(self.snapshot)
        result.update(project=self.snapshot["project"], project_path=self.snapshot["project_path"],
                      consistency=self.snapshot["consistency"])
        for summary, page in zip(result["pages"], self.snapshot["pages"]):
            summary.update(kind=page["kind"], uuid=page["document"]["uuid"],
                           name=page["document"].get("name"), mapping_details=page["mapping_issues"],
                           errors=page.get("raw", page).get("errors", []))
        return result

    def component(self, designator, page=None, offset=0, limit=100, fields=None):
        if not designator:
            raise QueryError("器件位号不能为空。")
        pages = [self._page(page)] if page else self.snapshot["pages"]
        matches = [(p, item) for p in pages for item in p["components"]
                   if isinstance(item.get("designator"), str)
                   and item["designator"].casefold() == designator.casefold()]
        items = []
        for p, component in matches:
            value = dict(component)
            value["page_id"] = p["id"]
            value["component_pins"] = [pin for pin in p["pins"] if pin["component_id"] == component["id"]]
            value["pin_count"] = len(value["component_pins"])
            items.append(value)
        fields = fields or tuple(dict.fromkeys(DEFAULT_FIELDS + ("netlist_properties", "source")))
        status = "ambiguous" if len(matches) > 1 else "not_found" if not matches else "ok"
        return self._result("component", designator, items, offset, limit, fields,
                            status=status, extra={"ambiguity": len(matches) > 1,
                                                  "incomplete": self.snapshot["status"] != "complete"})

    def pin(self, selector, page=None, offset=0, limit=100, fields=None, number=None):
        if not selector:
            raise QueryError("请提供引脚内部 ID、所属器件 ID 或名称。")
        pages = [self._page(page)] if page else self.snapshot["pages"]
        matches = []
        for p in pages:
            selected_components = {c["id"] for c in p["components"]
                                   if selector in (c["id"], c["internal_id"], c.get("designator"))}
            for pin in p["pins"]:
                selected = (selector in (pin["id"], pin["internal_id"], pin["component_id"], pin.get("name"))
                            or pin["component_id"] in selected_components)
                if selected and (number is None or pin["number"] == str(number)):
                    matches.append((p, pin))
        items = []
        for p, pin in matches:
            value = dict(pin)
            value["page_id"] = p["id"]
            items.append(value)
        owners = {pin["component_id"] for _, pin in matches}
        status = "ambiguous" if len(owners) > 1 else "not_found" if not matches else "ok"
        return self._result("pin", selector, items, offset, limit, fields,
                            status=status, extra={"ambiguity": len(owners) > 1,
                                                  "incomplete": self.snapshot["status"] != "complete"})

    def net(self, name, page=None, offset=0, limit=100, fields=None):
        if not name:
            raise QueryError("网名不能为空。")
        pages = [self._page(page)] if page else self.snapshot["pages"]
        matches = []
        for p in pages:
            for net in p["nets"]:
                if name not in (net["id"], net["name"]):
                    continue
                components = {c["id"]: c for c in p["components"]}
                members = [{**{key: value for key, value in pin.items() if key != "raw"},
                            "kind": "pin", "id": pin["id"], "pin": pin,
                            "component": components.get(pin["component_id"])}
                           for pin in p["pins"] if pin["id"] in net["pin_ids"]]
                mapped_netlist_pins = {
                    (member["component"].get("netlist_component_key"), member["pin"]["number"])
                    for member in members
                }
                members.extend({"kind": "standalone_pad", "id": pad["id"], "pad": pad}
                               for pad in p.get("standalone_pads", [])
                               if pad["id"] in net.get("standalone_pad_ids", []))
                members.extend({"kind": "unmapped_netlist_pin", **member}
                               for member in net.get("netlist_members", [])
                               if (member.get("component_key"), member.get("pin_key")) not in mapped_netlist_pins)
                matches.append((p, net, members))
        flat_members = [(p, net, member) for p, net, members in matches for member in members]
        offset, limit = self._validate_page_args(offset, limit)
        selected_members = flat_members[offset:offset + limit]
        if fields:
            known = {"kind", "id", "page_id", "net_id", "pin", "component", "pad",
                     "number", "name", "type", "connection_state", "observed_net",
                     "component_id", "internal_id", "designator", "model", "value",
                     "properties", "mapping_status", "netlist_members", "pin_ids",
                     "standalone_pad_ids", "raw", "source", "source_refs", "component_key", "pin_key"}
            if set(fields) - known:
                raise QueryError("未知成员字段：" + ", ".join(sorted(set(fields) - known)))
            projected = []
            for p, net, member in selected_members:
                row = {"page_id": p["id"], "net_id": net["id"], **member}
                projected.append({key: value for key, value in row.items() if key in fields})
            member_rows = projected
        else:
            member_rows = [{"page_id": p["id"], "net_id": net["id"], **member}
                           for p, net, member in selected_members]
        status = "ambiguous" if len(matches) > 1 else "not_found" if not matches else "ok"
        return {"snapshot_id": self.snapshot["snapshot_id"], "kind": "net", "selector": name,
                "status": status, "matched_count": len(flat_members),
                "network_count": len(matches), "returned_count": len(member_rows),
                "offset": offset, "limit": limit,
                "has_more": offset + len(member_rows) < len(flat_members),
                "ambiguity": len(matches) > 1,
                "incomplete": self.snapshot["status"] != "complete",
                "snapshot_status": self.snapshot["status"], "snapshot_errors": self.snapshot["errors"],
                "missing_pages": self.snapshot["missing_pages"],
                "networks": [{"page_id": p["id"], "id": net["id"], "name": net["name"], "source_refs": net.get("source_refs", [])}
                             for p, net, _ in matches], "members": member_rows}

    @staticmethod
    def _validate_page_args(offset, limit):
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            raise QueryError("offset 必须为非负整数。")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 1000:
            raise QueryError("limit 必须为 1 到 1000。")
        return offset, limit

    def search(self, query, kinds=("component", "pin", "net"), page=None, offset=0,
               limit=100, fields=None):
        if not query:
            raise QueryError("搜索词不能为空。")
        allowed = {"component", "pin", "net"}
        if not kinds or set(kinds) - allowed:
            raise QueryError("搜索类型仅支持 component、pin、net。")
        pages = [self._page(page)] if page else self.snapshot["pages"]
        needle = query.casefold()
        matches = []
        for p in pages:
            if "component" in kinds:
                for item in p["components"]:
                    if needle in str(item).casefold():
                        matches.append({"kind": "component", "page_id": p["id"], **item})
            if "pin" in kinds:
                for item in p["pins"]:
                    if needle in str(item).casefold():
                        matches.append({"kind": "pin", "page_id": p["id"], **item})
            if "net" in kinds:
                for item in p["nets"]:
                    if needle in item["name"].casefold():
                        matches.append({"kind": "net", "page_id": p["id"], **item})
        return self._result("search", query, matches, offset, limit, fields,
                            status="ok" if matches else "not_found")

    def geometry(self, geometry_type, page, offset=0, limit=100):
        selected = self._page(page)
        group = geometry_group(selected, geometry_type)
        return self._result("geometry:" + geometry_type, page, group["items"], offset, limit,
                            status=group["status"], full_items=True,
                            extra={"incomplete": selected["status"] != "complete",
                                   "page_id": selected["id"], "source": group.get("source"),
                                   "source_refs": group.get("source_refs", [])})

    def rules(self, page, offset=0, limit=100, fields=None):
        selected = self._page(page)
        fields = fields or ("name", "value", "source", "source_refs", "index", "availability")
        return self._result("rules", page, rule_items(selected), offset, limit, fields,
                            status="partial" if selected["status"] != "complete" else "ok",
                            extra={"incomplete": selected["status"] != "complete"})

    def cross_board(self, designator=None, net=None, offset=0, limit=100, fields=None):
        self._validate_page_args(offset, limit)
        if bool(designator) == bool(net):
            raise QueryError("跨板查询请提供一个 designator 或一个 net。")
        schematics = [p for p in self.snapshot["pages"] if p["kind"] == "schematic"]
        pcbs = [p for p in self.snapshot["pages"] if p["kind"] == "pcb"]
        if designator:
            sch = [{"page_id": p["id"], **c} for p in schematics for c in p["components"]
                   if isinstance(c.get("designator"), str) and c["designator"].casefold() == designator.casefold()]
            pcb = [{"page_id": p["id"], **c} for p in pcbs for c in p["components"]
                   if isinstance(c.get("designator"), str) and c["designator"].casefold() == designator.casefold()]
            pcb_unmatched = []
            for p in pcbs:
                netlist = unmatched_netlist_components(p)
                keys = [key for key, item in netlist.items()
                        if str((item.get("props") or {}).get("Designator", "")).casefold()
                        == designator.casefold()]
                for key in keys:
                    pads = [pad for pad in p.get("standalone_pads", [])
                            if pad["raw"].get("net") in {
                                info.get("net") for info in netlist[key].get("pinInfoMap", {}).values()
                                if info.get("net")
                            }]
                    pcb_unmatched.append({"page_id": p["id"], "netlist_component_key": key,
                                          "netlist_component": netlist[key],
                                          "matching_standalone_pads": pads})
            sch_unique = {item.get("unique_id") for item in sch if item.get("unique_id")}
            pcb_unique = {item.get("unique_id") for item in pcb if item.get("unique_id")}
            unresolved_keys = {item.get("netlist_component_key") for item in pcb_unmatched}
            distinct_pcb = [item for item in pcb
                            if item.get("netlist_component_key") not in unresolved_keys]
            ambiguity = len(sch) > 1 or len(distinct_pcb) + len(pcb_unmatched) > 1
            if ambiguity:
                status = "ambiguous"
            elif sch and pcb and not pcb_unmatched and sch_unique & pcb_unique:
                status = "matched"
            elif sch and pcb:
                status = "unresolved"
            elif sch and pcb_unmatched:
                status = "netlist_unmatched"
            elif sch:
                status = "schematic_only"
            elif pcb:
                status = "pcb_only"
            else:
                status = "not_found"
            candidates = [{"kind": "schematic", **item} for item in sch]
            candidates.extend({"kind": "pcb", **item} for item in pcb)
            candidates.extend({"kind": "pcb_netlist_unmatched", **item} for item in pcb_unmatched)
            return self._result("cross_board_component", designator, candidates, offset, limit,
                                fields or DEFAULT_FIELDS + ("netlist_component_key", "netlist_component",
                                                             "matching_standalone_pads"),
                                status=status, extra={"unique_ids_match": bool(sch_unique & pcb_unique),
                                                      "ambiguity": ambiguity,
                                                      "schematic_count": len(sch), "pcb_count": len(pcb),
                                                      "pcb_unmatched_count": len(pcb_unmatched)})
        if net:
            result = []
            for kind, pages in (("schematic", schematics), ("pcb", pcbs)):
                for p in pages:
                    for item in p["nets"]:
                        if item["name"] == net:
                            result.append({"kind": kind, "page_id": p["id"], **item})
            return self._result("cross_board_net", net, result, offset, limit, fields,
                                status="ok" if result else "not_found",
                                extra={"association_basis": "same_net_name_only"})
        raise QueryError("跨板查询需要提供 designator 或 net。")
