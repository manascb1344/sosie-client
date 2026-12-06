"""Small CLI-wide conventions that more than one module needs.

A Typer group's context does not reach its subcommands, so a short help flag has to be repeated in
every module that builds one - which is why the constant lives here rather than beside the command
modules, where importing it would create a cycle.
"""

SHORT_HELP = {"help_option_names": ["-h", "--help"]}
