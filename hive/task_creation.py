"""Pure initial task state, shared by normal and atomic enterprise creation.

This function grants no access, opens no transaction and performs no dispatch.
Resource visibility and any server-only ``extra`` fields belong to the caller.
"""
import time

from hive.models import TaskCreate


def initial_task_record(request, *, extra=None, now=None):
    data = request.model_dump(exclude={"scope"}) if isinstance(request,TaskCreate) else dict(request)
    scope = request.scope if isinstance(request,TaskCreate) else data.pop("scope","private")
    start_paused = data.pop("start_paused",False)
    record = {**data,"status":"paused" if start_paused else "queued",
        "pre_pause_status":"queued" if start_paused else None,"step":0,"tokens_used":0,"tokens_reserved":0,
        "policy_version":1,"goal_version":1,"lease_epoch":0,"lease_until":0,
        "next_run_at":time.time() if now is None else now,"faults":0,**(extra or {})}
    return scope,record
