from typing import Annotated

from pydantic import BaseModel, Field, JsonValue


class Value(BaseModel):
    value: JsonValue


class Entry(Value):
    version: Annotated[int, Field(ge=0)]
