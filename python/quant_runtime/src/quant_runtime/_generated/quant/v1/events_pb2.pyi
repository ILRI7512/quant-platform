import datetime

from google.protobuf import timestamp_pb2 as _timestamp_pb2
from quant.v1 import common_pb2 as _common_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf.internal import enum_type_wrapper as _enum_type_wrapper
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class Channel(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    CHANNEL_UNSPECIFIED: _ClassVar[Channel]
    CHANNEL_HEALTH: _ClassVar[Channel]
    CHANNEL_LOG: _ClassVar[Channel]
    CHANNEL_MARKET: _ClassVar[Channel]
    CHANNEL_ORDERS: _ClassVar[Channel]
    CHANNEL_SYSTEM: _ClassVar[Channel]

class CloseReason(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    CLOSE_REASON_UNSPECIFIED: _ClassVar[CloseReason]
    CLOSE_REASON_SHUTDOWN: _ClassVar[CloseReason]
    CLOSE_REASON_PROTOCOL_ERROR: _ClassVar[CloseReason]
    CLOSE_REASON_SUBSCRIBER_OVERFLOW: _ClassVar[CloseReason]
    CLOSE_REASON_UNAUTHORIZED: _ClassVar[CloseReason]
    CLOSE_REASON_RESYNC_REQUIRED: _ClassVar[CloseReason]

class OrderState(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    ORDER_STATE_UNSPECIFIED: _ClassVar[OrderState]
    ORDER_STATE_SUBMITTED: _ClassVar[OrderState]
    ORDER_STATE_ACCEPTED: _ClassVar[OrderState]
    ORDER_STATE_REJECTED: _ClassVar[OrderState]
    ORDER_STATE_FILLED: _ClassVar[OrderState]
    ORDER_STATE_CANCELLED: _ClassVar[OrderState]
CHANNEL_UNSPECIFIED: Channel
CHANNEL_HEALTH: Channel
CHANNEL_LOG: Channel
CHANNEL_MARKET: Channel
CHANNEL_ORDERS: Channel
CHANNEL_SYSTEM: Channel
CLOSE_REASON_UNSPECIFIED: CloseReason
CLOSE_REASON_SHUTDOWN: CloseReason
CLOSE_REASON_PROTOCOL_ERROR: CloseReason
CLOSE_REASON_SUBSCRIBER_OVERFLOW: CloseReason
CLOSE_REASON_UNAUTHORIZED: CloseReason
CLOSE_REASON_RESYNC_REQUIRED: CloseReason
ORDER_STATE_UNSPECIFIED: OrderState
ORDER_STATE_SUBMITTED: OrderState
ORDER_STATE_ACCEPTED: OrderState
ORDER_STATE_REJECTED: OrderState
ORDER_STATE_FILLED: OrderState
ORDER_STATE_CANCELLED: OrderState

class LogRecord(_message.Message):
    __slots__ = ("at", "level", "target", "message", "request_id", "fields")
    class FieldsEntry(_message.Message):
        __slots__ = ("key", "value")
        KEY_FIELD_NUMBER: _ClassVar[int]
        VALUE_FIELD_NUMBER: _ClassVar[int]
        key: str
        value: str
        def __init__(self, key: _Optional[str] = ..., value: _Optional[str] = ...) -> None: ...
    AT_FIELD_NUMBER: _ClassVar[int]
    LEVEL_FIELD_NUMBER: _ClassVar[int]
    TARGET_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    REQUEST_ID_FIELD_NUMBER: _ClassVar[int]
    FIELDS_FIELD_NUMBER: _ClassVar[int]
    at: _timestamp_pb2.Timestamp
    level: str
    target: str
    message: str
    request_id: str
    fields: _containers.ScalarMap[str, str]
    def __init__(self, at: _Optional[_Union[datetime.datetime, _timestamp_pb2.Timestamp, _Mapping]] = ..., level: _Optional[str] = ..., target: _Optional[str] = ..., message: _Optional[str] = ..., request_id: _Optional[str] = ..., fields: _Optional[_Mapping[str, str]] = ...) -> None: ...

class MarketTick(_message.Message):
    __slots__ = ("symbol", "bid", "ask", "at", "source", "synthetic")
    SYMBOL_FIELD_NUMBER: _ClassVar[int]
    BID_FIELD_NUMBER: _ClassVar[int]
    ASK_FIELD_NUMBER: _ClassVar[int]
    AT_FIELD_NUMBER: _ClassVar[int]
    SOURCE_FIELD_NUMBER: _ClassVar[int]
    SYNTHETIC_FIELD_NUMBER: _ClassVar[int]
    symbol: str
    bid: float
    ask: float
    at: _timestamp_pb2.Timestamp
    source: str
    synthetic: bool
    def __init__(self, symbol: _Optional[str] = ..., bid: _Optional[float] = ..., ask: _Optional[float] = ..., at: _Optional[_Union[datetime.datetime, _timestamp_pb2.Timestamp, _Mapping]] = ..., source: _Optional[str] = ..., synthetic: _Optional[bool] = ...) -> None: ...

class OrderStatus(_message.Message):
    __slots__ = ("order_id", "symbol", "state", "filled_quantity", "average_price", "at", "reason")
    ORDER_ID_FIELD_NUMBER: _ClassVar[int]
    SYMBOL_FIELD_NUMBER: _ClassVar[int]
    STATE_FIELD_NUMBER: _ClassVar[int]
    FILLED_QUANTITY_FIELD_NUMBER: _ClassVar[int]
    AVERAGE_PRICE_FIELD_NUMBER: _ClassVar[int]
    AT_FIELD_NUMBER: _ClassVar[int]
    REASON_FIELD_NUMBER: _ClassVar[int]
    order_id: str
    symbol: str
    state: OrderState
    filled_quantity: float
    average_price: float
    at: _timestamp_pb2.Timestamp
    reason: _common_pb2.ErrorDetail
    def __init__(self, order_id: _Optional[str] = ..., symbol: _Optional[str] = ..., state: _Optional[_Union[OrderState, str]] = ..., filled_quantity: _Optional[float] = ..., average_price: _Optional[float] = ..., at: _Optional[_Union[datetime.datetime, _timestamp_pb2.Timestamp, _Mapping]] = ..., reason: _Optional[_Union[_common_pb2.ErrorDetail, _Mapping]] = ...) -> None: ...

class ClientMessage(_message.Message):
    __slots__ = ("request_id", "hello", "subscribe", "unsubscribe", "ping")
    REQUEST_ID_FIELD_NUMBER: _ClassVar[int]
    HELLO_FIELD_NUMBER: _ClassVar[int]
    SUBSCRIBE_FIELD_NUMBER: _ClassVar[int]
    UNSUBSCRIBE_FIELD_NUMBER: _ClassVar[int]
    PING_FIELD_NUMBER: _ClassVar[int]
    request_id: str
    hello: Hello
    subscribe: Subscribe
    unsubscribe: Unsubscribe
    ping: Ping
    def __init__(self, request_id: _Optional[str] = ..., hello: _Optional[_Union[Hello, _Mapping]] = ..., subscribe: _Optional[_Union[Subscribe, _Mapping]] = ..., unsubscribe: _Optional[_Union[Unsubscribe, _Mapping]] = ..., ping: _Optional[_Union[Ping, _Mapping]] = ...) -> None: ...

class ServerMessage(_message.Message):
    __slots__ = ("sequence", "at", "request_id", "welcome", "error", "log", "market_tick", "order_status", "health", "pong", "ack", "going_away", "gap", "replay_complete")
    SEQUENCE_FIELD_NUMBER: _ClassVar[int]
    AT_FIELD_NUMBER: _ClassVar[int]
    REQUEST_ID_FIELD_NUMBER: _ClassVar[int]
    WELCOME_FIELD_NUMBER: _ClassVar[int]
    ERROR_FIELD_NUMBER: _ClassVar[int]
    LOG_FIELD_NUMBER: _ClassVar[int]
    MARKET_TICK_FIELD_NUMBER: _ClassVar[int]
    ORDER_STATUS_FIELD_NUMBER: _ClassVar[int]
    HEALTH_FIELD_NUMBER: _ClassVar[int]
    PONG_FIELD_NUMBER: _ClassVar[int]
    ACK_FIELD_NUMBER: _ClassVar[int]
    GOING_AWAY_FIELD_NUMBER: _ClassVar[int]
    GAP_FIELD_NUMBER: _ClassVar[int]
    REPLAY_COMPLETE_FIELD_NUMBER: _ClassVar[int]
    sequence: int
    at: _timestamp_pb2.Timestamp
    request_id: str
    welcome: Welcome
    error: _common_pb2.ErrorDetail
    log: LogRecord
    market_tick: MarketTick
    order_status: OrderStatus
    health: _common_pb2.ComponentHealth
    pong: Pong
    ack: _common_pb2.Ack
    going_away: GoingAway
    gap: Gap
    replay_complete: ReplayComplete
    def __init__(self, sequence: _Optional[int] = ..., at: _Optional[_Union[datetime.datetime, _timestamp_pb2.Timestamp, _Mapping]] = ..., request_id: _Optional[str] = ..., welcome: _Optional[_Union[Welcome, _Mapping]] = ..., error: _Optional[_Union[_common_pb2.ErrorDetail, _Mapping]] = ..., log: _Optional[_Union[LogRecord, _Mapping]] = ..., market_tick: _Optional[_Union[MarketTick, _Mapping]] = ..., order_status: _Optional[_Union[OrderStatus, _Mapping]] = ..., health: _Optional[_Union[_common_pb2.ComponentHealth, _Mapping]] = ..., pong: _Optional[_Union[Pong, _Mapping]] = ..., ack: _Optional[_Union[_common_pb2.Ack, _Mapping]] = ..., going_away: _Optional[_Union[GoingAway, _Mapping]] = ..., gap: _Optional[_Union[Gap, _Mapping]] = ..., replay_complete: _Optional[_Union[ReplayComplete, _Mapping]] = ...) -> None: ...

class Gap(_message.Message):
    __slots__ = ("after_sequence", "lost_count")
    AFTER_SEQUENCE_FIELD_NUMBER: _ClassVar[int]
    LOST_COUNT_FIELD_NUMBER: _ClassVar[int]
    after_sequence: int
    lost_count: int
    def __init__(self, after_sequence: _Optional[int] = ..., lost_count: _Optional[int] = ...) -> None: ...

class Features(_message.Message):
    __slots__ = ("supported",)
    SUPPORTED_FIELD_NUMBER: _ClassVar[int]
    supported: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, supported: _Optional[_Iterable[str]] = ...) -> None: ...

class ReplayComplete(_message.Message):
    __slots__ = ("through", "replayed", "contains_gap")
    THROUGH_FIELD_NUMBER: _ClassVar[int]
    REPLAYED_FIELD_NUMBER: _ClassVar[int]
    CONTAINS_GAP_FIELD_NUMBER: _ClassVar[int]
    through: int
    replayed: int
    contains_gap: bool
    def __init__(self, through: _Optional[int] = ..., replayed: _Optional[int] = ..., contains_gap: _Optional[bool] = ...) -> None: ...

class Hello(_message.Message):
    __slots__ = ("protocol", "client", "subscribe", "resume_after", "epoch", "features", "resume_scope")
    PROTOCOL_FIELD_NUMBER: _ClassVar[int]
    CLIENT_FIELD_NUMBER: _ClassVar[int]
    SUBSCRIBE_FIELD_NUMBER: _ClassVar[int]
    RESUME_AFTER_FIELD_NUMBER: _ClassVar[int]
    EPOCH_FIELD_NUMBER: _ClassVar[int]
    FEATURES_FIELD_NUMBER: _ClassVar[int]
    RESUME_SCOPE_FIELD_NUMBER: _ClassVar[int]
    protocol: _common_pb2.ProtocolVersion
    client: str
    subscribe: _containers.RepeatedScalarFieldContainer[Channel]
    resume_after: int
    epoch: str
    features: Features
    resume_scope: _containers.RepeatedScalarFieldContainer[Channel]
    def __init__(self, protocol: _Optional[_Union[_common_pb2.ProtocolVersion, _Mapping]] = ..., client: _Optional[str] = ..., subscribe: _Optional[_Iterable[_Union[Channel, str]]] = ..., resume_after: _Optional[int] = ..., epoch: _Optional[str] = ..., features: _Optional[_Union[Features, _Mapping]] = ..., resume_scope: _Optional[_Iterable[_Union[Channel, str]]] = ...) -> None: ...

class Welcome(_message.Message):
    __slots__ = ("client", "protocol", "channels", "connection_id", "resync_required", "replayed_from", "epoch", "first_available_sequence", "history_complete", "features")
    CLIENT_FIELD_NUMBER: _ClassVar[int]
    PROTOCOL_FIELD_NUMBER: _ClassVar[int]
    CHANNELS_FIELD_NUMBER: _ClassVar[int]
    CONNECTION_ID_FIELD_NUMBER: _ClassVar[int]
    RESYNC_REQUIRED_FIELD_NUMBER: _ClassVar[int]
    REPLAYED_FROM_FIELD_NUMBER: _ClassVar[int]
    EPOCH_FIELD_NUMBER: _ClassVar[int]
    FIRST_AVAILABLE_SEQUENCE_FIELD_NUMBER: _ClassVar[int]
    HISTORY_COMPLETE_FIELD_NUMBER: _ClassVar[int]
    FEATURES_FIELD_NUMBER: _ClassVar[int]
    client: str
    protocol: _common_pb2.ProtocolVersion
    channels: _containers.RepeatedScalarFieldContainer[Channel]
    connection_id: str
    resync_required: bool
    replayed_from: int
    epoch: str
    first_available_sequence: int
    history_complete: bool
    features: Features
    def __init__(self, client: _Optional[str] = ..., protocol: _Optional[_Union[_common_pb2.ProtocolVersion, _Mapping]] = ..., channels: _Optional[_Iterable[_Union[Channel, str]]] = ..., connection_id: _Optional[str] = ..., resync_required: _Optional[bool] = ..., replayed_from: _Optional[int] = ..., epoch: _Optional[str] = ..., first_available_sequence: _Optional[int] = ..., history_complete: _Optional[bool] = ..., features: _Optional[_Union[Features, _Mapping]] = ...) -> None: ...

class Subscribe(_message.Message):
    __slots__ = ("channels",)
    CHANNELS_FIELD_NUMBER: _ClassVar[int]
    channels: _containers.RepeatedScalarFieldContainer[Channel]
    def __init__(self, channels: _Optional[_Iterable[_Union[Channel, str]]] = ...) -> None: ...

class Unsubscribe(_message.Message):
    __slots__ = ("channels",)
    CHANNELS_FIELD_NUMBER: _ClassVar[int]
    channels: _containers.RepeatedScalarFieldContainer[Channel]
    def __init__(self, channels: _Optional[_Iterable[_Union[Channel, str]]] = ...) -> None: ...

class Ping(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class Pong(_message.Message):
    __slots__ = ("server_time",)
    SERVER_TIME_FIELD_NUMBER: _ClassVar[int]
    server_time: _timestamp_pb2.Timestamp
    def __init__(self, server_time: _Optional[_Union[datetime.datetime, _timestamp_pb2.Timestamp, _Mapping]] = ...) -> None: ...

class GoingAway(_message.Message):
    __slots__ = ("reason", "message", "retry_after_ms")
    REASON_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    RETRY_AFTER_MS_FIELD_NUMBER: _ClassVar[int]
    reason: CloseReason
    message: str
    retry_after_ms: int
    def __init__(self, reason: _Optional[_Union[CloseReason, str]] = ..., message: _Optional[str] = ..., retry_after_ms: _Optional[int] = ...) -> None: ...
