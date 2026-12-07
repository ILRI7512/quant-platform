import datetime

from google.protobuf import empty_pb2 as _empty_pb2
from google.protobuf import timestamp_pb2 as _timestamp_pb2
from quant.v1 import common_pb2 as _common_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class ServerInfo(_message.Message):
    __slots__ = ("version", "protocol", "started_at", "platform", "edition")
    VERSION_FIELD_NUMBER: _ClassVar[int]
    PROTOCOL_FIELD_NUMBER: _ClassVar[int]
    STARTED_AT_FIELD_NUMBER: _ClassVar[int]
    PLATFORM_FIELD_NUMBER: _ClassVar[int]
    EDITION_FIELD_NUMBER: _ClassVar[int]
    version: _common_pb2.Version
    protocol: _common_pb2.ProtocolVersion
    started_at: _timestamp_pb2.Timestamp
    platform: str
    edition: str
    def __init__(self, version: _Optional[_Union[_common_pb2.Version, _Mapping]] = ..., protocol: _Optional[_Union[_common_pb2.ProtocolVersion, _Mapping]] = ..., started_at: _Optional[_Union[datetime.datetime, _timestamp_pb2.Timestamp, _Mapping]] = ..., platform: _Optional[str] = ..., edition: _Optional[str] = ...) -> None: ...

class GetVersionRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class GetVersionResponse(_message.Message):
    __slots__ = ("server",)
    SERVER_FIELD_NUMBER: _ClassVar[int]
    server: ServerInfo
    def __init__(self, server: _Optional[_Union[ServerInfo, _Mapping]] = ...) -> None: ...

class NegotiateRequest(_message.Message):
    __slots__ = ("protocol", "client", "context")
    PROTOCOL_FIELD_NUMBER: _ClassVar[int]
    CLIENT_FIELD_NUMBER: _ClassVar[int]
    CONTEXT_FIELD_NUMBER: _ClassVar[int]
    protocol: _common_pb2.ProtocolVersion
    client: str
    context: _common_pb2.RequestContext
    def __init__(self, protocol: _Optional[_Union[_common_pb2.ProtocolVersion, _Mapping]] = ..., client: _Optional[str] = ..., context: _Optional[_Union[_common_pb2.RequestContext, _Mapping]] = ...) -> None: ...

class NegotiateResponse(_message.Message):
    __slots__ = ("compatible", "protocol", "error", "server_time")
    COMPATIBLE_FIELD_NUMBER: _ClassVar[int]
    PROTOCOL_FIELD_NUMBER: _ClassVar[int]
    ERROR_FIELD_NUMBER: _ClassVar[int]
    SERVER_TIME_FIELD_NUMBER: _ClassVar[int]
    compatible: bool
    protocol: _common_pb2.ProtocolVersion
    error: _common_pb2.ErrorDetail
    server_time: _timestamp_pb2.Timestamp
    def __init__(self, compatible: _Optional[bool] = ..., protocol: _Optional[_Union[_common_pb2.ProtocolVersion, _Mapping]] = ..., error: _Optional[_Union[_common_pb2.ErrorDetail, _Mapping]] = ..., server_time: _Optional[_Union[datetime.datetime, _timestamp_pb2.Timestamp, _Mapping]] = ...) -> None: ...

class GetHealthRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class GetHealthResponse(_message.Message):
    __slots__ = ("status", "components", "checked_at")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    COMPONENTS_FIELD_NUMBER: _ClassVar[int]
    CHECKED_AT_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.HealthStatus
    components: _containers.RepeatedCompositeFieldContainer[_common_pb2.ComponentHealth]
    checked_at: _timestamp_pb2.Timestamp
    def __init__(self, status: _Optional[_Union[_common_pb2.HealthStatus, str]] = ..., components: _Optional[_Iterable[_Union[_common_pb2.ComponentHealth, _Mapping]]] = ..., checked_at: _Optional[_Union[datetime.datetime, _timestamp_pb2.Timestamp, _Mapping]] = ...) -> None: ...

class EchoRequest(_message.Message):
    __slots__ = ("context", "payload")
    CONTEXT_FIELD_NUMBER: _ClassVar[int]
    PAYLOAD_FIELD_NUMBER: _ClassVar[int]
    context: _common_pb2.RequestContext
    payload: str
    def __init__(self, context: _Optional[_Union[_common_pb2.RequestContext, _Mapping]] = ..., payload: _Optional[str] = ...) -> None: ...

class EchoResponse(_message.Message):
    __slots__ = ("payload", "request_id", "processing_micros", "server_version")
    PAYLOAD_FIELD_NUMBER: _ClassVar[int]
    REQUEST_ID_FIELD_NUMBER: _ClassVar[int]
    PROCESSING_MICROS_FIELD_NUMBER: _ClassVar[int]
    SERVER_VERSION_FIELD_NUMBER: _ClassVar[int]
    payload: str
    request_id: str
    processing_micros: int
    server_version: str
    def __init__(self, payload: _Optional[str] = ..., request_id: _Optional[str] = ..., processing_micros: _Optional[int] = ..., server_version: _Optional[str] = ...) -> None: ...

class HealthEvent(_message.Message):
    __slots__ = ("status", "components", "observed_at", "sequence")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    COMPONENTS_FIELD_NUMBER: _ClassVar[int]
    OBSERVED_AT_FIELD_NUMBER: _ClassVar[int]
    SEQUENCE_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.HealthStatus
    components: _containers.RepeatedCompositeFieldContainer[_common_pb2.ComponentHealth]
    observed_at: _timestamp_pb2.Timestamp
    sequence: int
    def __init__(self, status: _Optional[_Union[_common_pb2.HealthStatus, str]] = ..., components: _Optional[_Iterable[_Union[_common_pb2.ComponentHealth, _Mapping]]] = ..., observed_at: _Optional[_Union[datetime.datetime, _timestamp_pb2.Timestamp, _Mapping]] = ..., sequence: _Optional[int] = ...) -> None: ...

class StreamHealthRequest(_message.Message):
    __slots__ = ("context", "max_events", "interval_ms")
    CONTEXT_FIELD_NUMBER: _ClassVar[int]
    MAX_EVENTS_FIELD_NUMBER: _ClassVar[int]
    INTERVAL_MS_FIELD_NUMBER: _ClassVar[int]
    context: _common_pb2.RequestContext
    max_events: int
    interval_ms: int
    def __init__(self, context: _Optional[_Union[_common_pb2.RequestContext, _Mapping]] = ..., max_events: _Optional[int] = ..., interval_ms: _Optional[int] = ...) -> None: ...
