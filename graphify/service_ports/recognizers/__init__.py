"""Java recognizers; each is ``recognize(context, index=None) -> list[Port]``.

The caller passes a :class:`~graphify.service_ports.annotations.ConstantIndex` of the corpus so that
constants and generated gRPC classes of other files are resolved. Test sources (``src/test/``) give
no ports: the recognizers skip them themselves.
"""

from graphify.service_ports.recognizers import quarkus, spring

RECOGNIZERS = (quarkus.recognize, spring.recognize)
