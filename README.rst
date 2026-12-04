Trame LLM
----------------------------------------

LLM helpers and components for trame

License
----------------------------------------

This library is OpenSource and follow the Apache Software License

Installation
----------------------------------------

Install the library with the extra for your client:

.. code-block:: console

    pip install "trame-llm[vue]"     # Vue apps (Vuetify)
    pip install "trame-llm[react]"   # React apps (MUI)


Configuration
----------------------------------------

trame-llm is provider-agnostic and works with any OpenAI-compatible API.
Set the following environment variables (e.g. in a ``.env`` file):

.. list-table::
   :header-rows: 1

   * - Variable
     - Required
     - Description
   * - ``LLM_PROVIDER``
     - No (default: ``openai``)
     - One of ``openai``, ``anthropic``, ``gemini``, ``llama``
   * - ``LLM_API_KEY``
     - Yes
     - API key for the chosen provider
   * - ``LLM_MODEL``
     - No
     - Model name override. Each provider has a built-in default (see below)
   * - ``LLM_BASEURL``
     - No
     - API endpoint override. Useful when pointing at a local Llama server

Provider defaults when ``LLM_MODEL`` is not set:

.. list-table::
   :header-rows: 1

   * - Provider
     - Default model
   * - ``openai``
     - ``gpt-4o``
   * - ``anthropic``
     - ``claude-opus-4-5``
   * - ``gemini``
     - ``gemini-2.0-flash``
   * - ``llama``
     - ``llama3``

Example ``.env`` for Anthropic::

    LLM_PROVIDER=anthropic
    LLM_API_KEY=sk-ant-...

Message colors
----------------------------------------

Each message has a tone that names its meaning: ``user``, ``assistant``,
``info``, ``tool``, ``success``, ``warning`` or ``error``. The Vue and React
panels both color messages from the matching CSS variable, so an app can
restyle them in one place:

.. code-block:: css

    :root {
      --trame-llm-assistant: #d1c4e9;
    }

Examples
----------------------------------------

``examples/widgets/app.py`` shows the chat panel with a sample conversation
that covers each message style. Run it with the Vue or the React client:

.. code-block:: console

    python examples/widgets/app.py
    python examples/widgets/app.py --react

From a source checkout, build the React components first with
``npm ci && npm run build`` in ``react-components``.

``examples/cone/app.py`` drives a VTK cone through an MCP server.
The ParaView MCP server lives in paraview-trame-components (``ptc.mcp``).

Development setup
----------------------------------------

We recommend using uv for setting up and managing a virtual environment for your development.

.. code-block:: console

    # Create venv and install all dependencies
    uv sync --all-extras --dev

    # Activate environment
    source .venv/bin/activate

    # Install commit analysis
    pre-commit install
    pre-commit install --hook-type commit-msg

    # Allow live code edit
    uv pip install -e .

For running tests and checks, you can run ``nox``.

.. code-block:: console

    # run all
    nox

    # lint
    nox -s lint

    # tests
    nox -s tests

Professional Support
----------------------------------------

* `Training <https://www.kitware.com/courses/trame/>`_: Learn how to confidently use trame from the expert developers at Kitware.
* `Support <https://www.kitware.com/trame/support/>`_: Our experts can assist your team as you build your web application and establish in-house expertise.
* `Custom Development <https://www.kitware.com/trame/support/>`_: Leverage Kitware’s 25+ years of experience to quickly build your web application.
