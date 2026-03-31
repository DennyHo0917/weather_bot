from __future__ import annotations

from decimal import Decimal
from typing import Any

from eth_abi import encode
from eth_utils import function_signature_to_4byte_selector, to_checksum_address
from pydantic import SecretStr

from pm_path_arb.common.errors import ConfigurationError
from pm_path_arb.common.security import WalletContext
from pm_path_arb.common.types import SignatureType

try:
    from py_builder_relayer_client.client import RelayClient
    from py_builder_relayer_client.models import OperationType, SafeTransaction
    from py_builder_signing_sdk.config import BuilderConfig
    from py_builder_signing_sdk.sdk_types import BuilderApiKeyCreds
except ImportError as exc:  # pragma: no cover - dependency presence is validated in runtime/tests
    raise ConfigurationError(
        "py-builder-relayer-client and py-builder-signing-sdk are required for settlement automation"
    ) from exc

_ZERO_BYTES32 = b"\x00" * 32
_ONE_SHARE_SCALE = Decimal("1000000")
_CONDITIONAL_TOKENS_ADDRESS = to_checksum_address("0x4D97DCd97eC945f40cF65F87097ACe5EA0476045")
_USDC_ADDRESS = to_checksum_address("0x2791Bca1f2de4661ED88A30C99A7a9449Aa84174")
_NEG_RISK_ADAPTER_ADDRESS_BY_CHAIN_ID = {
    137: to_checksum_address("0xd91E80cF2E7be2e162c6513ceD06f1dD0dA35296"),
    80001: to_checksum_address("0x9A6930BB811fe3dFE1c35e4502134B38EC54399C"),
}


def _secret_to_str(value: SecretStr | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    return str(value)


def _condition_bytes(condition_id: str) -> bytes:
    raw = bytes.fromhex(str(condition_id).removeprefix("0x"))
    if len(raw) != 32:
        raise ConfigurationError("condition_id must be 32 bytes")
    return raw


def _encode_call(function_signature: str, arg_types: list[str], args: list[object]) -> str:
    selector = function_signature_to_4byte_selector(function_signature)
    encoded = encode(arg_types, args)
    return "0x" + (selector + encoded).hex()


class PolymarketRelayerClientAdapter:
    def __init__(
        self,
        *,
        host: str,
        chain_id: int,
        wallet_context: WalletContext,
        builder_api_key: str | None,
        builder_api_secret: SecretStr | str | None,
        builder_api_passphrase: SecretStr | str | None,
        client_factory: Any | None = None,
    ) -> None:
        if wallet_context.signature_type != SignatureType.PROXY_WALLET:
            raise ConfigurationError("relayer adapter requires signature_type=2")
        if not wallet_context.funder_address:
            raise ConfigurationError("relayer adapter requires funder_address")
        if wallet_context.signer_private_key is None:
            raise ConfigurationError("relayer adapter requires signer private key")

        self._host = host.rstrip("/")
        self._chain_id = chain_id
        self._wallet_context = wallet_context
        self._builder_api_key = builder_api_key
        self._builder_api_secret = _secret_to_str(builder_api_secret)
        self._builder_api_passphrase = _secret_to_str(builder_api_passphrase)
        self._client_factory = client_factory or RelayClient
        self._client = self._build_client()

    def is_available(self) -> bool:
        return self._client is not None

    def get_expected_safe(self) -> str | None:
        if self._client is None:
            return None
        return str(self._client.get_expected_safe())

    def get_transaction(self, transaction_id: str) -> list[dict[str, Any]]:
        if self._client is None:
            return []
        payload = self._client.get_transaction(transaction_id)
        if isinstance(payload, list):
            return [item for item in payload if isinstance(item, dict)]
        return []

    def get_neg_risk_adapter_address(self) -> str | None:
        return _NEG_RISK_ADAPTER_ADDRESS_BY_CHAIN_ID.get(self._chain_id)

    def execute_redeem_positions(
        self,
        *,
        condition_id: str,
        index_sets: list[int],
        metadata: str | None = None,
    ) -> dict[str, str | None]:
        call_data = _encode_call(
            "redeemPositions(address,bytes32,bytes32,uint256[])",
            ["address", "bytes32", "bytes32", "uint256[]"],
            [_USDC_ADDRESS, _ZERO_BYTES32, _condition_bytes(condition_id), index_sets],
        )
        return self._execute_single_call(
            target_address=_CONDITIONAL_TOKENS_ADDRESS,
            call_data=call_data,
            metadata=metadata,
        )

    def execute_neg_risk_redeem_positions(
        self,
        *,
        condition_id: str,
        amounts: list[int],
        metadata: str | None = None,
    ) -> dict[str, str | None]:
        adapter_address = self.get_neg_risk_adapter_address()
        if adapter_address is None:
            raise ConfigurationError(f"neg risk adapter is not configured for chain_id={self._chain_id}")
        call_data = _encode_call(
            "redeemPositions(bytes32,uint256[])",
            ["bytes32", "uint256[]"],
            [_condition_bytes(condition_id), amounts],
        )
        return self._execute_single_call(
            target_address=adapter_address,
            call_data=call_data,
            metadata=metadata,
        )

    def execute_merge_positions(
        self,
        *,
        condition_id: str,
        partition: list[int],
        amount_raw: int,
        metadata: str | None = None,
    ) -> dict[str, str | None]:
        call_data = _encode_call(
            "mergePositions(address,bytes32,bytes32,uint256[],uint256)",
            ["address", "bytes32", "bytes32", "uint256[]", "uint256"],
            [_USDC_ADDRESS, _ZERO_BYTES32, _condition_bytes(condition_id), partition, amount_raw],
        )
        return self._execute_single_call(
            target_address=_CONDITIONAL_TOKENS_ADDRESS,
            call_data=call_data,
            metadata=metadata,
        )

    def execute_neg_risk_merge_positions(
        self,
        *,
        condition_id: str,
        amount_raw: int,
        metadata: str | None = None,
    ) -> dict[str, str | None]:
        adapter_address = self.get_neg_risk_adapter_address()
        if adapter_address is None:
            raise ConfigurationError(f"neg risk adapter is not configured for chain_id={self._chain_id}")
        call_data = _encode_call(
            "mergePositions(bytes32,uint256)",
            ["bytes32", "uint256"],
            [_condition_bytes(condition_id), amount_raw],
        )
        return self._execute_single_call(
            target_address=adapter_address,
            call_data=call_data,
            metadata=metadata,
        )

    def execute_set_approval_for_all(
        self,
        *,
        operator: str,
        approved: bool,
        metadata: str | None = None,
    ) -> dict[str, str | None]:
        call_data = _encode_call(
            "setApprovalForAll(address,bool)",
            ["address", "bool"],
            [to_checksum_address(operator), approved],
        )
        return self._execute_single_call(
            target_address=_CONDITIONAL_TOKENS_ADDRESS,
            call_data=call_data,
            metadata=metadata,
        )

    @staticmethod
    def shares_to_raw_units(size_tokens: Decimal) -> int:
        scaled = (size_tokens * _ONE_SHARE_SCALE).to_integral_value()
        return int(max(scaled, 0))

    def _execute_single_call(
        self,
        *,
        target_address: str,
        call_data: str,
        metadata: str | None,
    ) -> dict[str, str | None]:
        if self._client is None:
            raise ConfigurationError("builder credentials are required for relayer execution")
        response = self._client.execute(
            [
                SafeTransaction(
                    to=target_address,
                    operation=OperationType.Call,
                    data=call_data,
                    value="0",
                )
            ],
            metadata=metadata or "",
        )
        return {
            "transaction_id": getattr(response, "transaction_id", None),
            "transaction_hash": getattr(response, "transaction_hash", None),
        }

    def _build_client(self) -> Any | None:
        if not (
            self._builder_api_key
            and self._builder_api_secret
            and self._builder_api_passphrase
        ):
            return None

        builder_config = BuilderConfig(
            local_builder_creds=BuilderApiKeyCreds(
                key=self._builder_api_key,
                secret=self._builder_api_secret,
                passphrase=self._builder_api_passphrase,
            )
        )
        client = self._client_factory(
            relayer_url=self._host,
            chain_id=self._chain_id,
            private_key=_secret_to_str(self._wallet_context.signer_private_key),
            builder_config=builder_config,
        )
        expected_safe = str(client.get_expected_safe())
        if expected_safe.lower() != self._wallet_context.funder_address.lower():
            raise ConfigurationError(
                "relayer derived safe does not match funder_address; expected signature_type=2 proxy wallet"
            )
        return client
