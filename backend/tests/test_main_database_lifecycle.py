import asyncio
from types import SimpleNamespace

import main


class CloseCounter:
    def __init__(self):
        self.calls = 0

    def close(self):
        self.calls += 1


class MiddlewareLayer:
    def __init__(self, app=None, limiter=None):
        self.app = app
        self.limiter = limiter


def test_lifespan_closes_process_database_resources_and_shared_limiters(monkeypatch):
    audit = CloseCounter()
    plans = CloseCounter()
    gitops = CloseCounter()
    limiter = CloseCounter()

    monkeypatch.setattr(main, "audit_trail", audit)
    monkeypatch.setattr(main, "action_plan_store", plans)
    monkeypatch.setattr(main, "gitops_registry", gitops)

    stack = MiddlewareLayer(
        limiter=limiter,
        app=MiddlewareLayer(app=MiddlewareLayer()),
    )
    application = SimpleNamespace(middleware_stack=stack)

    async def exercise_lifespan():
        async with main.lifespan(application):
            assert (audit.calls, plans.calls, gitops.calls, limiter.calls) == (0, 0, 0, 0)

    asyncio.run(exercise_lifespan())
    assert (audit.calls, plans.calls, gitops.calls, limiter.calls) == (1, 1, 1, 1)


def test_lifespan_cleanup_continues_after_a_resource_close_failure(monkeypatch):
    class BrokenResource:
        def close(self):
            raise RuntimeError("sensitive connection details")

    plans = CloseCounter()
    gitops = CloseCounter()
    monkeypatch.setattr(main, "audit_trail", BrokenResource())
    monkeypatch.setattr(main, "action_plan_store", plans)
    monkeypatch.setattr(main, "gitops_registry", gitops)

    application = SimpleNamespace(middleware_stack=MiddlewareLayer())

    async def exercise_lifespan():
        async with main.lifespan(application):
            pass

    asyncio.run(exercise_lifespan())
    assert plans.calls == 1
    assert gitops.calls == 1
