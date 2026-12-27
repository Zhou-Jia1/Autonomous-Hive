import pytest

from hive.api import create_app


@pytest.mark.asyncio
async def test_event_stream_closes_cleanly_when_stop_races_its_authentication(tmp_path, monkeypatch):
    app = create_app(tmp_path, run_workers=False)
    auth, store = app.state.auth, app.state.store
    owner, _ = auth.register("stream-owner@test.local", "stream identity password", "管理员")
    user, token = auth.register("stream-member@test.local", "stream identity password", "成员", invite_token=auth.invite(owner))
    events = store.events

    def revoked_between_auth_and_read(principal, **kwargs):
        auth.set_member_status(owner, user.user_id, {"enabled": False, "version": 0, "reason": "验证推送停用竞态"})
        return events(principal, **kwargs)

    monkeypatch.setattr(store, "events", revoked_between_auth_and_read)

    class Request:
        def __init__(self):
            from starlette.datastructures import Headers
            self.headers = Headers({"authorization": "Bearer " + token})
            self.cookies = {}

        async def is_disconnected(self):
            return False

    route = next(route for route in app.routes if getattr(route, "path", None) == "/api/events/stream")
    response = await route.endpoint(Request(), user=user)
    with pytest.raises(StopAsyncIteration):
        await response.body_iterator.__anext__()
