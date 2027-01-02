"""Lazy domain entry hook: acquire authority before user or resource row locks."""


def fence_mutation(store, connection, tenant_id):
    from hive.enterprise.tool_read_access import authority_mutation_guard_for_tenant

    authority_mutation_guard_for_tenant(store, connection, tenant_id)
