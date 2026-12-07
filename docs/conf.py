import os
import sys

sys.path.insert(0, os.path.abspath(".."))

from circuitgenome import __version__ as release  # noqa: E402

project = "CircuitGenome"
author = "CircuitGenome Contributors"

extensions = [
    "sphinx.ext.autodoc",
    "sphinx.ext.napoleon",
    "sphinx.ext.viewcode",
    "sphinx.ext.intersphinx",
    "sphinx.ext.mathjax",
]

autodoc_member_order = "bysource"
autodoc_typehints = "description"
napoleon_google_docstring = False
napoleon_numpy_docstring = False

intersphinx_mapping = {"python": ("https://docs.python.org/3", None)}

html_theme = "furo"
html_theme_options = {
    "light_logo": "logo_transparent.png",
    "dark_logo": "logo_transparent.png",
    "source_repository": "https://github.com/analog-ml/CircuitGenome",
    "source_branch": "main",
    "source_directory": "docs/",
}
html_static_path = ["_static", "images"]
# Pre-rendered standalone pages (the prediction-error explorer), copied
# verbatim into the build output.
html_extra_path = ["_extra"]
html_css_files = ["custom.css"]
html_title = "CircuitGenome"
