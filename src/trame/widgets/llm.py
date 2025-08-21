from trame_llm.widgets.llm import *


def initialize(server):
    from trame_llm import module

    server.enable_module(module)
