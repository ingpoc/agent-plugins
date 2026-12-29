"""Non-mutating service replies for compact dispatch tests."""


class PlanRPCFixture:
    def call(self, method, params=None, *, retry=True):
        if method == "execute_plan" and params.get("validate_only") is True and not retry:
            return {"ok": True, "validated": True, "dispatched": False}
        if method == "takeover_probe":
            return {"ok": True, "user_takeover": False}
        raise AssertionError(f"unexpected RPC {method}")
