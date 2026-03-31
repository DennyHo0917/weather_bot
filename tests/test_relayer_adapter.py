from pydantic import SecretStr
from eth_utils import function_signature_to_4byte_selector

from pm_path_arb.common.security import WalletContext
from pm_path_arb.common.types import SignatureType
from pm_path_arb.infra.polymarket.relayer import PolymarketRelayerClientAdapter


class _FakeRelayerResponse:
    def __init__(self, transaction_id: str, transaction_hash: str) -> None:
        self.transaction_id = transaction_id
        self.transaction_hash = transaction_hash


class _FakeRelayClient:
    def __init__(self, *, relayer_url, chain_id: int, private_key: str, builder_config) -> None:
        del relayer_url, chain_id, private_key, builder_config
        self.calls: list[tuple[str, list[object], str | None]] = []

    def get_expected_safe(self) -> str:
        return "0x2222222222222222222222222222222222222222"

    def execute(self, transactions: list[object], metadata: str | None = None):
        self.calls.append(("execute", transactions, metadata))
        return _FakeRelayerResponse("txn-1", "0xhash")

    def get_transaction(self, transaction_id: str):
        return [{"id": transaction_id, "state": "STATE_CONFIRMED"}]


def _wallet_context() -> WalletContext:
    return WalletContext(
        signature_type=SignatureType.PROXY_WALLET,
        signer_address="0x1111111111111111111111111111111111111111",
        funder_address="0x2222222222222222222222222222222222222222",
        signer_private_key=SecretStr("0xabc123"),
    )


def test_relayer_adapter_encodes_redeem_merge_and_approval_calls() -> None:
    fake_client = _FakeRelayClient(
        relayer_url="https://relayer-v2.polymarket.com",
        chain_id=137,
        private_key="0xabc123",
        builder_config=object(),
    )
    adapter = PolymarketRelayerClientAdapter(
        host="https://relayer-v2.polymarket.com",
        chain_id=137,
        wallet_context=_wallet_context(),
        builder_api_key="builder-key",
        builder_api_secret=SecretStr("builder-secret"),
        builder_api_passphrase=SecretStr("builder-passphrase"),
        client_factory=lambda **kwargs: fake_client,
    )

    redeem = adapter.execute_redeem_positions(
        condition_id="0x" + "11" * 32,
        index_sets=[1, 2],
        metadata="redeem-task",
    )
    neg_risk_redeem = adapter.execute_neg_risk_redeem_positions(
        condition_id="0x" + "12" * 32,
        amounts=[5_000_000, 0],
        metadata="neg-risk-redeem-task",
    )
    merge = adapter.execute_merge_positions(
        condition_id="0x" + "22" * 32,
        partition=[1, 2],
        amount_raw=5_000_000,
        metadata="merge-task",
    )
    neg_risk_merge = adapter.execute_neg_risk_merge_positions(
        condition_id="0x" + "23" * 32,
        amount_raw=5_000_000,
        metadata="neg-risk-merge-task",
    )
    approval = adapter.execute_set_approval_for_all(
        operator="0x1111111111111111111111111111111111111111",
        approved=True,
        metadata="approval-task",
    )

    assert adapter.is_available() is True
    assert redeem["transaction_id"] == "txn-1"
    assert neg_risk_redeem["transaction_id"] == "txn-1"
    assert merge["transaction_hash"] == "0xhash"
    assert neg_risk_merge["transaction_hash"] == "0xhash"
    assert approval["transaction_id"] == "txn-1"
    assert len(fake_client.calls) == 5
    redeem_tx = fake_client.calls[0][1][0]
    neg_risk_redeem_tx = fake_client.calls[1][1][0]
    merge_tx = fake_client.calls[2][1][0]
    neg_risk_merge_tx = fake_client.calls[3][1][0]
    approval_tx = fake_client.calls[4][1][0]
    assert redeem_tx.to == "0x4D97DCd97eC945f40cF65F87097ACe5EA0476045"
    assert neg_risk_redeem_tx.to == "0xd91E80cF2E7be2e162c6513ceD06f1dD0dA35296"
    assert redeem_tx.data.startswith(
        "0x" + function_signature_to_4byte_selector(
            "redeemPositions(address,bytes32,bytes32,uint256[])"
        ).hex()
    )
    assert neg_risk_redeem_tx.data.startswith(
        "0x" + function_signature_to_4byte_selector(
            "redeemPositions(bytes32,uint256[])"
        ).hex()
    )
    assert merge_tx.data.startswith(
        "0x" + function_signature_to_4byte_selector(
            "mergePositions(address,bytes32,bytes32,uint256[],uint256)"
        ).hex()
    )
    assert neg_risk_merge_tx.data.startswith(
        "0x" + function_signature_to_4byte_selector(
            "mergePositions(bytes32,uint256)"
        ).hex()
    )
    assert approval_tx.data.startswith(
        "0x" + function_signature_to_4byte_selector(
            "setApprovalForAll(address,bool)"
        ).hex()
    )
