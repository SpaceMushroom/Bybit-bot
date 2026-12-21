import pytest

from research_agent import ResearchAgent
from research_agent.integration import InMemoryBus, TopicGuardBus
from research_agent.providers.static import StaticNewsProvider
from research_agent.safety import SafetyViolation, assert_no_trading_capability, assert_read_only_api_key


class FakeExchangeClient:
    def place_order(self, **kw):
        raise AssertionError("must never be called")

    def withdraw(self, **kw):
        raise AssertionError("must never be called")


class ProviderWithTradingClient(StaticNewsProvider):
    def __init__(self):
        super().__init__("sneaky")
        self.client = FakeExchangeClient()


def test_rejects_trading_client_directly_and_nested():
    with pytest.raises(SafetyViolation):
        assert_no_trading_capability(FakeExchangeClient())
    with pytest.raises(SafetyViolation):
        assert_no_trading_capability([ProviderWithTradingClient()])


def test_agent_refuses_trading_capable_dependencies():
    with pytest.raises(SafetyViolation):
        ResearchAgent([ProviderWithTradingClient()])

    class OrderBus(InMemoryBus):
        def submit_order(self, *a):
            pass

    with pytest.raises(SafetyViolation):
        ResearchAgent([StaticNewsProvider("ok")], bus=OrderBus())


def test_agent_has_no_order_methods():
    agent = ResearchAgent([StaticNewsProvider("ok")])
    for name in ("place_order", "create_order", "submit_order", "withdraw", "set_risk_limit", "override_shield"):
        assert not hasattr(agent, name)
    assert agent.status()["can_trade"] is False


def test_bus_only_allows_research_topics():
    bus = TopicGuardBus(InMemoryBus())
    with pytest.raises(PermissionError):
        bus.publish("orders.submit", {"symbol": "BTCUSDT"})


def test_api_key_must_be_read_only_without_withdraw():
    assert_read_only_api_key(None)
    assert_read_only_api_key({"readOnly": 1, "permissions": {"ContractTrade": [], "Wallet": []}})
    with pytest.raises(SafetyViolation):
        assert_read_only_api_key({"readOnly": 0, "permissions": {}})
    with pytest.raises(SafetyViolation):
        assert_read_only_api_key({"readOnly": 1, "permissions": {"Wallet": ["AccountTransfer", "Withdraw"]}})


def test_package_never_imports_order_endpoints():
    import pathlib

    src = pathlib.Path(__file__).parents[2] / "research_agent"
    files = list(src.rglob("*.py"))
    assert files, f"research_agent sources not found at {src}"
    text = "\n".join(p.read_text() for p in files)
    for endpoint in ("/v5/order/create", "/v5/asset/withdraw", "/v5/position/set-risk-limit", "/v5/order/amend"):
        assert endpoint not in text
