from trame_llm.widgets.llm import *  # noqa: F403


def initialize(server):
    from trame_llm import module

    server.enable_module(module)
