from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pm_path_arb.common.errors import ConfigurationError
from pm_path_arb.common.security import ApiCredentials, WalletContext
from pm_path_arb.common.time import utc_now
from pm_path_arb.common.types import SignatureType
from pm_path_arb.domain.services.protocols import AuthCredentialStore
from pydantic import SecretStr

try:
    from py_clob_client_v2.client import ClobClient
    from py_clob_client_v2.clob_types import (
        ApiCreds as SdkApiCreds,
        AssetType,
        BalanceAllowanceParams,
        BuilderConfig,
        OpenOrderParams,
        OrderArgs,
        OrderMarketCancelParams,
        OrderPayload,
        OrderType,
        PartialCreateOrderOptions,
        TradeParams,
    )
    from py_clob_client_v2.constants import BYTES32_ZERO
except ImportError as exc:  # pragma: no cover - dependency presence is validated in runtime/tests
    raise ConfigurationError(
        "py-clob-client-v2 is required for authenticated Polymarket trading"
    ) from exc


def _secret_to_str(value: SecretStr | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    return str(value)


class ClobTradingClientAdapter:
    def __init__(
        self,
        host: str,
        chain_id: int,
        wallet_context: WalletContext,
        credential_store: AuthCredentialStore,
        client_factory: Callable[..., Any] | None = None,
        builder_code: str | None = None,
    ) -> None:
        if wallet_context.signature_type != SignatureType.PROXY_WALLET:
            raise ConfigurationError("live trading adapter must be initialized with signature_type=2")
        if not wallet_context.funder_address:
            raise ConfigurationError("live trading adapter requires a funder address")
        if wallet_context.signer_private_key is None:
            raise ConfigurationError("live trading adapter requires signer private key for L1/L2 auth")

        self._host = host.rstrip("/")
        self._chain_id = chain_id
        self._wallet_context = wallet_context
        self._credential_store = credential_store
        self._client_factory = client_factory or ClobClient
        self._builder_code = builder_code

    @property
    def wallet_context(self) -> WalletContext:
        return self._wallet_context

    def load_api_credentials(self) -> ApiCredentials | None:
        return self._credential_store.load()

    def create_or_derive_api_credentials(self, nonce: int | None = None) -> ApiCredentials:
        sdk_client = self._make_sdk_client()
        sdk_creds = sdk_client.create_or_derive_api_key(nonce=nonce)
        if sdk_creds is None:
            raise ConfigurationError("failed to create or derive API credentials")
        credentials = self._from_sdk_creds(sdk_creds)
        self._credential_store.save(credentials)
        return credentials

    def set_api_credentials(self, credentials: ApiCredentials) -> None:
        self._credential_store.save(credentials)

    def create_order(
        self,
        order_args: dict[str, Any],
        *,
        options: dict[str, Any] | None = None,
    ) -> Any:
        sdk_client = self._make_sdk_client()
        return sdk_client.create_order(
            self._build_order_args(order_args),
            self._build_partial_create_order_options(options),
        )

    def submit_signed_order(self, order_args: dict) -> dict:
        signed_order = order_args.get("signed_order")
        if signed_order is None:
            signed_order = self.create_order(
                order_args.get("order_args", order_args),
                options=order_args.get("options"),
            )
        sdk_client = self._make_level_2_sdk_client()
        order_type = self._resolve_order_type(order_args.get("order_type", "GTC"))
        return sdk_client.post_order(signed_order, order_type)

    def create_and_submit_order(
        self,
        order_args: dict[str, Any],
        *,
        options: dict[str, Any] | None = None,
        order_type: str = "GTC",
    ) -> dict:
        return self._make_level_2_sdk_client().create_and_post_order(
            self._build_order_args(order_args),
            self._build_partial_create_order_options(options),
            self._resolve_order_type(order_type),
        )

    def get_order(self, order_id: str) -> dict:
        return self._make_level_2_sdk_client().get_order(order_id)

    def get_open_orders(
        self,
        *,
        order_id: str | None = None,
        market_id: str | None = None,
        asset_id: str | None = None,
        next_cursor: str | None = "MA==",
    ) -> Any:
        sdk_client = self._make_level_2_sdk_client()
        params = OpenOrderParams(id=order_id, market=market_id, asset_id=asset_id)
        if hasattr(sdk_client, "get_open_orders"):
            return sdk_client.get_open_orders(params=params, next_cursor=next_cursor)
        return sdk_client.get_orders(params=params, next_cursor=next_cursor)

    def get_trades(
        self,
        *,
        trade_id: str | None = None,
        maker_address: str | None = None,
        market_id: str | None = None,
        asset_id: str | None = None,
        before: int | None = None,
        after: int | None = None,
        next_cursor: str | None = "MA==",
    ) -> Any:
        params = TradeParams(
            id=trade_id,
            maker_address=maker_address,
            market=market_id,
            asset_id=asset_id,
            before=before,
            after=after,
        )
        return self._make_level_2_sdk_client().get_trades(params=params, next_cursor=next_cursor)

    def cancel_order(self, order_id: str) -> dict:
        return self._make_level_2_sdk_client().cancel_order(OrderPayload(orderID=order_id))

    def cancel_orders(self, order_ids: list[str]) -> dict:
        return self._make_level_2_sdk_client().cancel_orders(order_ids)

    def cancel_all_orders(self) -> dict:
        return self._make_level_2_sdk_client().cancel_all()

    def cancel_market_orders(self, *, market_id: str = "", asset_id: str = "") -> dict:
        return self._make_level_2_sdk_client().cancel_market_orders(
            OrderMarketCancelParams(market=market_id, asset_id=asset_id)
        )

    def get_balance_allowance(
        self,
        *,
        asset_type: str,
        token_id: str | None = None,
        signature_type: int | None = None,
    ) -> dict:
        params = BalanceAllowanceParams(
            asset_type=self._resolve_asset_type(asset_type),
            token_id=token_id,
            signature_type=signature_type if signature_type is not None else int(self._wallet_context.signature_type),
        )
        return self._make_level_2_sdk_client().get_balance_allowance(params=params)

    def update_balance_allowance(
        self,
        *,
        asset_type: str,
        token_id: str | None = None,
        signature_type: int | None = None,
    ) -> dict:
        params = BalanceAllowanceParams(
            asset_type=self._resolve_asset_type(asset_type),
            token_id=token_id,
            signature_type=signature_type if signature_type is not None else int(self._wallet_context.signature_type),
        )
        return self._make_level_2_sdk_client().update_balance_allowance(params=params)

    def get_api_keys(self) -> dict:
        return self._make_level_2_sdk_client().get_api_keys()

    def delete_api_key(self) -> dict:
        return self._make_level_2_sdk_client().delete_api_key()

    def _make_sdk_client(self, credentials: ApiCredentials | None = None) -> Any:
        return self._client_factory(
            host=self._host,
            chain_id=self._chain_id,
            key=_secret_to_str(self._wallet_context.signer_private_key),
            creds=self._to_sdk_creds(credentials) if credentials is not None else None,
            signature_type=int(self._wallet_context.signature_type),
            funder=self._wallet_context.funder_address,
            builder_config=(
                BuilderConfig(builder_code=self._builder_code) if self._builder_code else None
            ),
        )

    def _make_level_2_sdk_client(self) -> Any:
        credentials = self._credential_store.load()
        if credentials is None:
            raise ConfigurationError("API credentials are required for Level 2 Polymarket trading requests")
        return self._make_sdk_client(credentials)

    @staticmethod
    def _from_sdk_creds(sdk_creds: SdkApiCreds) -> ApiCredentials:
        return ApiCredentials(
            key=sdk_creds.api_key,
            secret=sdk_creds.api_secret,
            passphrase=sdk_creds.api_passphrase,
            created_at=utc_now(),
        )

    @staticmethod
    def _to_sdk_creds(credentials: ApiCredentials) -> SdkApiCreds:
        return SdkApiCreds(
            api_key=credentials.key,
            api_secret=_secret_to_str(credentials.secret),
            api_passphrase=_secret_to_str(credentials.passphrase),
        )

    @staticmethod
    def _resolve_order_type(value: str) -> str:
        normalized = str(value).upper()
        if normalized not in {
            OrderType.GTC,
            OrderType.GTD,
            OrderType.FOK,
            OrderType.FAK,
        }:
            raise ConfigurationError(f"unsupported Polymarket order type: {value}")
        return normalized

    @staticmethod
    def _resolve_asset_type(value: str) -> str:
        normalized = str(value).upper()
        if normalized == AssetType.COLLATERAL:
            return AssetType.COLLATERAL
        if normalized == AssetType.CONDITIONAL:
            return AssetType.CONDITIONAL
        raise ConfigurationError(f"unsupported Polymarket asset type: {value}")

    @staticmethod
    def _build_order_args(order_args: dict[str, Any]) -> OrderArgs:
        side = str(order_args["side"]).upper()
        if side not in {"BUY", "SELL"}:
            raise ConfigurationError(f"unsupported Polymarket side: {order_args['side']}")
        return OrderArgs(
            token_id=str(order_args["token_id"]),
            price=float(order_args["price"]),
            size=float(order_args["size"]),
            side=side,
            expiration=int(order_args.get("expiration", 0)),
            builder_code=str(order_args.get("builder_code", BYTES32_ZERO)),
            metadata=str(order_args.get("metadata", BYTES32_ZERO)),
        )

    @staticmethod
    def _build_partial_create_order_options(
        options: dict[str, Any] | None,
    ) -> PartialCreateOrderOptions | None:
        if not options:
            return None
        return PartialCreateOrderOptions(
            tick_size=options.get("tick_size"),
            neg_risk=options.get("neg_risk"),
        )
