"""The tenant client's command surface: only what a tenant can do.

No operator command is registered here, and nothing this app imports may reach one: the boundary is
a property of the tree, so a test can assert it.
"""

from sosie import cli_common
from sosie.client import ServerError
from sosie.commands import auth, result, tenant_logs, tenant_status, tenant_submit

TENANT = [auth, result, tenant_submit, tenant_status, tenant_logs]

HELP = "Submit a job to a sosie platform server, watch it, and read its result and logs back."

app = cli_common.build(TENANT, HELP)


def main() -> None:
    cli_common.main(TENANT, (ServerError,), HELP)


if __name__ == "__main__":
    main()
