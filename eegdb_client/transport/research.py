"""Adapt typed research responses to the Python helper APIs without JSON coercion."""
from .tcp_client import EEGDBTCPClient


def metadata(message):
    """Keep native 64-bit integers, absent optional fields and zero-valued IDs."""
    result = {}
    for field in message.DESCRIPTOR.fields:
        name = field.name
        if field.has_presence and not message.HasField(name):
            continue
        value = getattr(message, name)
        if field.is_repeated:
            if field.message_type and field.message_type.GetOptions().map_entry:
                value = dict(value)
            elif field.message_type:
                value = [metadata(item) for item in value]
            else:
                value = list(value)
        elif field.message_type:
            value = metadata(value)
        result[name] = value
    return result


def manifest(dataset):
    result = metadata(dataset)
    for member in result["members"]:
        member["channels"] = [
            dict(ch["channel"], end_index_exclusive=ch["end_index_exclusive"])
            for ch in member["channels"]
        ]
    return result
