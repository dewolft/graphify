from __future__ import annotations

from collections.abc import Mapping

import pytest

from graphify.service_ports.annotations import (
    ConstantIndex,
    Resolved,
    Unresolved,
    UnresolvedReason,
    annotation_arguments,
)
from graphify.service_ports.java_tree import ANNOTATION_TYPES, JavaFile, annotation_name, find_all

LISTENER_PATH = "orders/src/main/java/com/example/orders/OrderListener.java"
CONSTANTS_PATH = "common/src/main/java/com/example/common/OrderConstants.java"
CONSTANTS_SOURCE = """
package com.example.common;

public final class OrderConstants {
    public static final String PREFIX = "orders-";
    public static final String ORDERS = PREFIX + "created";
    private OrderConstants() {}
}
"""


class RecordingReader:
    def __init__(self, files: Mapping[str, str | None]):
        self.files = files
        self.calls: list[str] = []

    def __call__(self, relative: str) -> bytes | None:
        self.calls.append(relative)
        text = self.files.get(relative)
        return None if text is None else text.encode()


def _arguments(
    source: str,
    annotation: str = "Incoming",
    files: Mapping[str, str] | None = None,
    reader: RecordingReader | None = None,
) -> dict:
    java_file = JavaFile.parse(LISTENER_PATH, source.encode())
    if reader is None and files is not None:
        reader = RecordingReader(files)
    index = None if reader is None else ConstantIndex(list(reader.files), reader)
    node = next(
        node
        for node in find_all(java_file.root, ANNOTATION_TYPES)
        if annotation_name(node) == annotation
    )
    return annotation_arguments(node, java_file, index)


def _listener(annotation: str, body: str = "", imports: str = "") -> str:
    return f"""
package com.example.orders;
{imports}
public class OrderListener {{
    {body}
    {annotation}
    public void onOrder(String payload) {{}}
}}
"""


def _value(source: str, files: Mapping[str, str] | None = None):
    return _arguments(source, files=files)["value"]


def test_simple_literal():
    assert _value(_listener('@Incoming("orders")')) == Resolved(("orders",))


def test_explicit_value_element():
    assert _value(_listener('@Incoming(value = "orders")')) == Resolved(("orders",))


def test_named_elements():
    arguments = _arguments(
        _listener('@KafkaListener(topics = "orders", groupId = "billing")'),
        annotation="KafkaListener",
    )
    assert arguments == {"topics": Resolved(("orders",)), "groupId": Resolved(("billing",))}


def test_array_of_literals():
    arguments = _arguments(
        _listener('@KafkaListener(topics = {"orders", "refunds"})'), annotation="KafkaListener"
    )
    assert arguments["topics"] == Resolved(("orders", "refunds"))


def test_marker_annotation_has_no_arguments():
    assert _arguments(_listener("@Incoming"), annotation="Incoming") == {}


def test_escape_sequences_are_decoded():
    assert _value(_listener(r'@Incoming("a\"bA\\")')) == Resolved(('a"bA\\',))


def test_concatenation_of_literals():
    assert _value(_listener('@Incoming("orders" + "-" + "created")')) == Resolved(
        ("orders-created",)
    )


def test_constant_of_the_same_class():
    source = _listener("@Incoming(CHANNEL)", body='static final String CHANNEL = "orders";')
    assert _value(source) == Resolved(("orders",))


def test_constant_of_the_same_class_qualified_by_its_name():
    source = _listener(
        "@Incoming(OrderListener.CHANNEL)", body='private static final String CHANNEL = "orders";'
    )
    assert _value(source) == Resolved(("orders",))


def test_constant_built_from_another_constant():
    body = (
        'static final String PREFIX = "orders-"; static final String CHANNEL = PREFIX + "created";'
    )
    assert _value(_listener("@Incoming(CHANNEL)", body=body)) == Resolved(("orders-created",))


def test_constant_of_an_enclosing_class():
    source = """
package com.example.orders;
public class OrderListener {
    static final String CHANNEL = "orders";
    static class Inner {
        @Incoming(CHANNEL)
        public void onOrder(String payload) {}
    }
}
"""
    assert _value(source) == Resolved(("orders",))


def test_constant_of_an_interface_is_implicitly_static_final():
    source = """
package com.example.orders;
public interface OrderListener {
    String CHANNEL = "orders";
    @Incoming(CHANNEL)
    void onOrder(String payload);
}
"""
    assert _value(source) == Resolved(("orders",))


def test_constant_of_a_repository_constants_class_through_an_import():
    source = _listener(
        "@Incoming(OrderConstants.ORDERS)", imports="import com.example.common.OrderConstants;"
    )
    assert _value(source, files={CONSTANTS_PATH: CONSTANTS_SOURCE}) == Resolved(("orders-created",))


def test_constant_of_a_repository_class_with_a_fully_qualified_name():
    source = _listener("@Incoming(com.example.common.OrderConstants.ORDERS)")
    assert _value(source, files={CONSTANTS_PATH: CONSTANTS_SOURCE}) == Resolved(("orders-created",))


def test_constant_through_a_static_import():
    source = _listener(
        "@Incoming(ORDERS)", imports="import static com.example.common.OrderConstants.ORDERS;"
    )
    assert _value(source, files={CONSTANTS_PATH: CONSTANTS_SOURCE}) == Resolved(("orders-created",))


def test_constant_through_a_static_wildcard_import():
    source = _listener(
        "@Incoming(ORDERS)", imports="import static com.example.common.OrderConstants.*;"
    )
    assert _value(source, files={CONSTANTS_PATH: CONSTANTS_SOURCE}) == Resolved(("orders-created",))


def test_concatenation_with_a_repository_constant():
    source = _listener(
        '@Incoming(OrderConstants.PREFIX + "updated")',
        imports="import com.example.common.OrderConstants;",
    )
    assert _value(source, files={CONSTANTS_PATH: CONSTANTS_SOURCE}) == Resolved(("orders-updated",))


def test_the_index_reads_only_the_referenced_class_through_the_injected_reader():
    reader = RecordingReader(
        {
            CONSTANTS_PATH: CONSTANTS_SOURCE,
            "billing/src/main/java/com/example/billing/BillingConstants.java": "class X {}",
        }
    )
    source = _listener(
        "@Incoming(OrderConstants.ORDERS)", imports="import com.example.common.OrderConstants;"
    )
    _arguments(source, reader=reader)
    assert reader.calls == [CONSTANTS_PATH]


def test_the_index_parses_each_file_once():
    reader = RecordingReader({CONSTANTS_PATH: CONSTANTS_SOURCE})
    source = _listener(
        "@Incoming(OrderConstants.ORDERS + OrderConstants.PREFIX)",
        imports="import com.example.common.OrderConstants;",
    )
    _arguments(source, reader=reader)
    assert reader.calls == [CONSTANTS_PATH]


def test_import_chooses_between_classes_with_the_same_name():
    other = "billing/src/main/java/com/example/billing/OrderConstants.java"
    files = {
        CONSTANTS_PATH: CONSTANTS_SOURCE,
        other: 'package com.example.billing; public class OrderConstants { static final String ORDERS = "x"; }',
    }
    source = _listener(
        "@Incoming(OrderConstants.ORDERS)", imports="import com.example.common.OrderConstants;"
    )
    assert _value(source, files=files) == Resolved(("orders-created",))


def test_same_package_class_needs_no_import():
    same_package = "orders/src/main/java/com/example/orders/Channels.java"
    files = {
        same_package: 'package com.example.orders; class Channels { static final String IN = "orders"; }',
        "other/src/main/java/com/example/other/Channels.java": 'package com.example.other; class Channels { static final String IN = "x"; }',
    }
    assert _value(_listener("@Incoming(Channels.IN)"), files=files) == Resolved(("orders",))


@pytest.mark.parametrize(
    ("annotation", "body", "files", "reason"),
    [
        ("@Incoming(MISSING)", "", None, UnresolvedReason.UNKNOWN_CONSTANT),
        (
            "@Incoming(CHANNEL)",
            'static String CHANNEL = "orders";',
            None,
            UnresolvedReason.NOT_CONSTANT,
        ),
        (
            "@Incoming(CHANNEL)",
            'final String CHANNEL = "orders";',
            None,
            UnresolvedReason.NOT_CONSTANT,
        ),
        ("@Incoming(Topics.name())", "", None, UnresolvedReason.UNSUPPORTED_EXPRESSION),
        ('@Incoming("orders" + 1)', "", None, UnresolvedReason.UNSUPPORTED_EXPRESSION),
        (
            "@Incoming(SIZE)",
            "static final int SIZE = 3;",
            None,
            UnresolvedReason.UNSUPPORTED_EXPRESSION,
        ),
        (
            "@Incoming(A)",
            "static final String A = B; static final String B = A;",
            None,
            UnresolvedReason.CONSTANT_CHAIN_TOO_DEEP,
        ),
        ("@Incoming(ExternalConstants.ORDERS)", "", None, UnresolvedReason.UNKNOWN_CLASS),
        (
            "@Incoming(ExternalConstants.ORDERS)",
            "",
            {CONSTANTS_PATH: CONSTANTS_SOURCE},
            UnresolvedReason.UNKNOWN_CLASS,
        ),
        (
            "@Incoming(OrderConstants.MISSING)",
            "",
            {CONSTANTS_PATH: CONSTANTS_SOURCE},
            UnresolvedReason.UNKNOWN_CONSTANT,
        ),
        (
            "@Incoming(OrderConstants.ORDERS)",
            "",
            {
                CONSTANTS_PATH: CONSTANTS_SOURCE,
                "b/src/main/java/com/example/b/OrderConstants.java": CONSTANTS_SOURCE,
            },
            UnresolvedReason.AMBIGUOUS_CLASS,
        ),
    ],
)
def test_everything_else_is_unresolved_with_a_reason(annotation, body, files, reason):
    value = _value(_listener(annotation, body=body), files=files)
    assert isinstance(value, Unresolved)
    assert value.reason is reason


def test_an_unresolved_element_makes_the_whole_array_unresolved():
    arguments = _arguments(
        _listener('@KafkaListener(topics = {"orders", MISSING})'), annotation="KafkaListener"
    )
    assert arguments["topics"].reason is UnresolvedReason.UNKNOWN_CONSTANT


def test_an_unreadable_constants_file_is_an_unknown_class():
    reader = RecordingReader({CONSTANTS_PATH: None})
    source = _listener(
        "@Incoming(OrderConstants.ORDERS)", imports="import com.example.common.OrderConstants;"
    )
    assert _arguments(source, reader=reader)["value"].reason is UnresolvedReason.UNKNOWN_CLASS


def test_unresolved_keeps_the_expression_text():
    assert _value(_listener("@Incoming(Topics.name())")).expression == "Topics.name()"


def test_reasons_are_english_strings():
    assert UnresolvedReason.UNKNOWN_CONSTANT.value == "unknown_constant"
