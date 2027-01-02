"""Permission-complete supplier event projections, with no persistent read cache."""

from datetime import datetime

from hive.enterprise.procurement_time import BUSINESS_ZONE, local_day, validate_as_of
from hive.enterprise.records import stable_id
from hive.enterprise.supplier_governance_base import SupplierGovernanceBase
from hive.enterprise.supplier_governance_contract import (
    ADMISSIONS,
    CATEGORIES,
    ENTITY_LINKS,
    ORIGIN_SCOPES,
    POLICIES,
    QUALIFICATION_WITHDRAWALS,
    QUALIFICATIONS,
)
from hive.store import ConflictError


def today():
    return datetime.now(BUSINESS_ZONE).date().isoformat()


def on_day(row, at):
    return row.get("valid_from", "0001-01-01") <= at <= row.get("valid_until", "9999-12-31")


def current(rows, previous):
    by_id = {r["id"]: r for r in rows}
    if len(by_id) != len(rows):
        raise ConflictError("治理版本重复。")
    replaced = set()
    for row in rows:
        old = row.get(previous)
        if old:
            if old not in by_id or old == row["id"] or old in replaced:
                raise ConflictError("治理版本必须形成唯一完整接续链。")
            replaced.add(old)
    heads = [r for r in rows if r["id"] not in replaced]
    if rows and len(heads) != 1:
        raise ConflictError("治理当前版本不唯一。")
    if heads:
        seen = set()
        row = heads[0]
        while row:
            if row["id"] in seen:
                raise ConflictError("治理版本存在环路。")
            seen.add(row["id"])
            row = by_id.get(row.get(previous))
        if len(seen) != len(rows):
            raise ConflictError("治理版本不能跨断开的历史链。")
    return heads[0] if heads else None


def effective_current(rows, previous, at):
    """Choose inside the complete causal chain, rather than removing parents."""
    head = current(rows, previous)
    by_id = {row["id"]: row for row in rows}
    while head and head.get("valid_from", "0001-01-01") > at:
        head = by_id.get(head.get(previous))
    return head


class SupplierState:
    def __init__(self, store, materials=None):
        self.store = store
        self.base = SupplierGovernanceBase(store, materials)

    def basis(self, c, user, kind, identifier):
        self.base.context(c, user, fact_refs=[(kind, identifier)])
        return self.base.raw(c, user, kind, identifier)

    def events(self, c, user, kind, field=None, value=None, at=None, predicate=None):
        validate_as_of(at)
        rows = self.base.rows(c, user, kind, field, value)
        result = []
        for row in rows:
            if predicate is not None and not predicate(row):
                continue
            if at is not None and local_day(row) > at:
                continue
            self.base.context(c, user, fact_refs=[(kind, row["id"])])
            result.append(row)
        return result

    def supplier(self, c, user, identifier, write=False):
        row = self.base.record(c, user, identifier, write=write)
        if row.get("object_key") != "supplier":
            raise ValueError("请选择真实供应商运营主档。")
        self.base.context(c, user, record_ids=[identifier])
        return row

    def link(self, c, user, supplier_id, at=None):
        links = self.events(c, user, ENTITY_LINKS, "supplier_id", supplier_id, at)
        entities = {r["entity_id"] for r in links}
        if len(entities) > 1:
            raise ConflictError("供应商存在未裁决的不同法定主体连接。")
        return links[-1] if links else None

    def policy(self, c, user, identifier):
        return self.basis(c, user, POLICIES, identifier)

    @staticmethod
    def scope_key(data):
        return stable_id(
            "supplier-scope",
            data["organization_unit_id"],
            data["category_key"],
            data["region"],
            data.get("buyer_id"),
        )

    def current_policy(self, c, user, policy, at=None):
        validate_as_of(at)
        at = today() if at is None else at
        rows = [
            r
            for r in self.base.rows(c, user, POLICIES, "scope_key", policy["scope_key"])
            if local_day(r) <= at
        ]
        head = effective_current(rows, "previous_policy_id", at)
        if head:
            self.basis(c, user, POLICIES, head["id"])
        return head

    def mapping(self, c, user, purchase_id, at=None):
        rows = self.events(c, user, ORIGIN_SCOPES, "purchase_id", purchase_id, at)
        return current(rows, "previous_mapping_id")

    @staticmethod
    def issue_origins(issue):
        return (
            {line["purchase_id"] for line in issue["lines"]}
            if issue.get("lines") is not None
            else {issue["purchase_id"]}
        )

    def _stored_issue_basis(self, c, user, issue, *, authorize_source=False):
        from hive.enterprise.records import RECORDS
        from hive.enterprise.supplier_governance_contract import ORDER_BASIS_FIELD, ORDER_BASIS_LOCK
        from hive.enterprise.supplier_issue_basis import checked_issue_basis

        source = self.base.raw(c, user, RECORDS, issue["source_id"])
        value = issue.get(ORDER_BASIS_FIELD)
        marker = source.get("domain_locks", {}).get(ORDER_BASIS_LOCK)
        if authorize_source:
            self.base.context(c, user, record_ids=[source["id"]])
        if marker is None and value is None:
            return None
        if (
            value is None
            or not isinstance(marker, dict)
            or set(marker) != {"issue_id", "basis_digest", "required"}
            or marker["required"] is not True
            or marker["issue_id"] != issue["id"]
        ):
            raise ConflictError("正式发行的原范围依据与来源固定标记不完整。")
        basis = checked_issue_basis(value, issue["supplier_id"], self.issue_origins(issue))
        if marker["basis_digest"] != stable_id(basis):
            raise ConflictError("正式发行的原范围依据与实际来源摘要不一致。")
        return basis

    def authorize_issue_basis(self, c, user, issue):
        """Validate frozen actual heads and current ACL, never today's gate."""
        basis = self._stored_issue_basis(c, user, issue, authorize_source=True)
        if basis is None:
            return None
        recorded = issue.get("recorded_at") or issue["created_at"]
        day = local_day({"recorded_at": recorded})
        instant = datetime.fromisoformat(recorded)

        def recorded_instant(row):
            local_day(row)
            return datetime.fromisoformat(row["recorded_at"])

        refs = []
        for row in basis["origin_mappings"]:
            if row["mapping_id"] is None:
                continue
            mappings = [
                item
                for item in self.base.rows(c, user, ORIGIN_SCOPES, "purchase_id", row["purchase_id"])
                if recorded_instant(item) <= instant
            ]
            mapping = current(mappings, "previous_mapping_id")
            policies = [
                item
                for item in self.base.rows(c, user, POLICIES, "scope_key", row["scope_key"])
                if recorded_instant(item) <= instant
            ]
            policy = effective_current(policies, "previous_policy_id", day)
            admissions = [
                item
                for item in self.base.rows(c, user, ADMISSIONS, "supplier_id", issue["supplier_id"])
                if item["scope_key"] == row["scope_key"] and recorded_instant(item) <= instant
            ]
            admission = effective_current(admissions, "previous_admission_id", day)
            if (
                mapping is None
                or policy is None
                or admission is None
                or mapping["id"] != row["mapping_id"]
                or mapping["scope_key"] != row["scope_key"]
                or policy["id"] != row["policy_id"]
                or admission["id"] != row["admission_id"]
                or admission["policy_id"] != policy["id"]
                or admission["scope_key"] != policy["scope_key"]
            ):
                raise ConflictError("发行冻结范围与实际当时批准映射、规则及准入不一致。")
            refs.extend(
                [(ORIGIN_SCOPES, mapping["id"]), (POLICIES, policy["id"]), (ADMISSIONS, admission["id"])]
            )
        self.base.context(c, user, fact_refs=refs)
        return basis

    def require_revision_scope(self, c, user, previous_issue, basis):
        """A new commitment may update versions, but cannot mix original scopes."""
        from hive.enterprise.supplier_issue_basis import checked_issue_basis

        try:
            supplier_id = basis["supplier_id"]
            origins = [row["purchase_id"] for row in basis["origin_mappings"]]
        except (TypeError, KeyError) as error:
            raise ConflictError("新增发行须使用完整实际治理依据。") from error
        basis = checked_issue_basis(basis, supplier_id, origins)
        if previous_issue is None:
            return basis
        self.base.context(c, user, fact_refs=[(previous_issue["kind"], previous_issue["id"])])
        if previous_issue["supplier_id"] != basis["supplier_id"]:
            return basis
        previous = self.issue_origins(previous_issue)
        for row in basis["origin_mappings"]:
            if row["purchase_id"] not in previous:
                continue
            original = self.historical_mapping(c, user, row["purchase_id"], previous_issue)
            scope_key = original["scope_key"] if original is not None else None
            if scope_key != row["scope_key"]:
                raise ConflictError(
                    "同一订单原需求的承诺范围不能在修订中混合变更；请先沿原链处理，并使用明确的新订单或原需求分配路径。"
                )
        return basis

    def historical_mapping(self, c, user, purchase_id, issue):
        """Select immutable old-promise scope; no current admission gate is run.

        Metadata is selected before authorization so unrelated scopes disclose
        nothing. The caller must authorize the selected mapping/issue closure.
        A later same-supplier revision or origin remap cannot move old promises.
        """
        from datetime import date, time

        from hive.enterprise.procurement_time import BUSINESS_ZONE

        def instant(value):
            local_day({"recorded_at": value})
            return datetime.fromisoformat(value)

        def origins_of(row):
            return (
                {line["purchase_id"] for line in row["lines"]}
                if row.get("lines") is not None
                else {row["purchase_id"]}
            )

        def checked_stamp(row):
            checked = self._stored_issue_basis(c, user, row)
            if checked is None:
                return None
            return {item["purchase_id"]: item for item in checked["origin_mappings"]}

        if purchase_id not in origins_of(issue):
            raise ConflictError("原需求不属于实际原订单。")
        active_stamp = checked_stamp(issue)
        root, seen = issue, set()
        while root.get("previous_issue_id"):
            if root["id"] in seen:
                raise ConflictError("订单原范围版本存在环路。")
            seen.add(root["id"])
            prior = self.base.raw(c, user, root["kind"], root["previous_issue_id"])
            if prior["order_id"] != issue["order_id"]:
                raise ConflictError("原范围不能跨正式订单。")
            if prior["supplier_id"] != issue["supplier_id"] or purchase_id not in origins_of(prior):
                break
            root = prior
        issued = instant(root.get("recorded_at") or root["created_at"])
        stamp = checked_stamp(root)
        selected = None
        if stamp is not None:
            selected = stamp[purchase_id]
            if selected["mapping_id"] is None:
                # A deliberate new unassigned basis is not a legacy issue.
                # Later mappings cannot silently turn it into a governed promise.
                if active_stamp is None or active_stamp[purchase_id]["scope_key"] != selected["scope_key"]:
                    raise ConflictError("同一未指定原范围的订单修订不能悄然改换履约归属。")
                return None
        else:
            # An unstamped issue written after governance activation is not
            # silently accepted as a legacy promise from the previous runtime.
            for policy in self.base.rows(c, user, POLICIES):
                if policy["enabled"]:
                    effective = datetime.combine(
                        date.fromisoformat(policy["valid_from"]), time.min, BUSINESS_ZONE
                    )
                    activation = max(instant(policy["recorded_at"]), effective)
                    if issued >= activation:
                        raise ConflictError("治理启用后的发行缺少原范围依据，须核对真实发行版本。")
        rows = self.base.rows(c, user, ORIGIN_SCOPES, "purchase_id", purchase_id)
        if not rows:
            if selected and selected["mapping_id"] is not None:
                raise ConflictError("原订单治理映射依据已缺失。")
            return None
        before = [row for row in rows if instant(row["recorded_at"]) <= issued]
        head = current(before, "previous_mapping_id") if before else None
        if selected and selected["mapping_id"] is not None:
            if (
                head is None
                or selected["mapping_id"] != head["id"]
                or selected["scope_key"] != head["scope_key"]
            ):
                raise ConflictError("订单固定范围与当时真实批准映射不一致。")
            day = issued.astimezone(BUSINESS_ZONE).date().isoformat()
            policies = [
                row
                for row in self.base.rows(c, user, POLICIES, "scope_key", head["scope_key"])
                if instant(row["recorded_at"]) <= issued
            ]
            policy = effective_current(policies, "previous_policy_id", day)
            admissions = [
                row
                for row in self.base.rows(c, user, ADMISSIONS, "supplier_id", root["supplier_id"])
                if row["scope_key"] == head["scope_key"] and instant(row["recorded_at"]) <= issued
            ]
            admission = effective_current(admissions, "previous_admission_id", day)
            if (
                policy is None
                or admission is None
                or selected["policy_id"] != policy["id"]
                or selected["admission_id"] != admission["id"]
                or admission["policy_id"] != policy["id"]
            ):
                raise ConflictError("订单原规则与准入依据不属于实际当时版本。")
            head = {
                **head,
                "historical_fact_refs": [
                    {"kind": POLICIES, "id": policy["id"]},
                    {"kind": ADMISSIONS, "id": admission["id"]},
                ],
            }
        elif head is None:
            current(rows, "previous_mapping_id")
            roots = [row for row in rows if not row.get("previous_mapping_id")]
            if len(roots) != 1:
                raise ConflictError("旧未治理履约缺少唯一首次正式范围指定。")
            head = roots[0]
        if issue is not root:
            following = active_stamp
            if stamp is not None and (
                following is None or following[purchase_id]["scope_key"] != selected["scope_key"]
            ):
                raise ConflictError("同一原订单修订不能悄然改换既有履约范围。")
            if stamp is None and following is not None:
                preserved = following[purchase_id]
                if preserved["scope_key"] != head["scope_key"]:
                    raise ConflictError("同一旧订单修订须沿用实际首次正式指定的范围。")
        return head

    def admission(self, c, user, supplier_id, scope_key, at=None):
        validate_as_of(at)
        rows = [
            r
            for r in self.base.rows(c, user, ADMISSIONS, "supplier_id", supplier_id)
            if r["scope_key"] == scope_key and (at is None or local_day(r) <= at)
        ]
        head = (
            current(rows, "previous_admission_id")
            if at is None
            else effective_current(rows, "previous_admission_id", at)
        )
        if head:
            self.basis(c, user, ADMISSIONS, head["id"])
        return head

    def qualification(self, c, user, identifier, at=None):
        qualification = self.basis(c, user, QUALIFICATIONS, identifier)
        validate_as_of(at)
        at = today() if at is None else at
        lineage = [
            r
            for r in self.base.rows(
                c, user, QUALIFICATIONS, "certificate_key", qualification["certificate_key"]
            )
            if local_day(r) <= at
        ]
        head = current(lineage, "previous_qualification_id")
        effective_head = effective_current(lineage, "previous_qualification_id", at)
        if effective_head:
            self.basis(c, user, QUALIFICATIONS, effective_head["id"])
        withdrawals = self.events(c, user, QUALIFICATION_WITHDRAWALS, "qualification_id", identifier, at)
        withdrawn = any(r["withdrawal_date"] <= at for r in withdrawals)
        return {
            **qualification,
            "current": bool(head and head["id"] == identifier),
            "effective_version": bool(effective_head and effective_head["id"] == identifier),
            "effective": bool(
                effective_head
                and effective_head["id"] == identifier
                and on_day(qualification, at)
                and not withdrawn
            ),
            "withdrawn": withdrawn,
            "expired": qualification["valid_until"] < at,
            "not_yet_valid": qualification["valid_from"] > at,
        }

    def category(self, c, user, identifier):
        return self.basis(c, user, CATEGORIES, identifier)

    @staticmethod
    def require_predecessor(head, identifier, label):
        if (head["id"] if head else None) != identifier:
            raise ConflictError(label + "当前版本已变化，须基于真实当前版本重新办理。")
