from trame_llm.widgets.llm import *  # noqa: F403
from trame_llm.widgets.mcp_servers import *  # noqa: F403
from trame_llm.widgets.model_picker import *  # noqa: F403


def initialize(server):
    from trame_llm import module

    server.enable_module(module)
