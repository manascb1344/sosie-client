# sosie

The client for a sosie platform: submit a job to a server, watch it, and read its result and logs
back. The server runs the job, so your machine only submits and reads - you can close it while the
job runs.

```bash
uvx sosie --help          # try it without installing
uv tool install sosie     # or install it
```

## Sign up

```bash
sosie auth signup <tenant> --server <url> --invite <code>
sosie auth whoami --server <url>
```

The token is stored at `~/.sosie/tenant.json`, readable only by you. It is shown once and cannot be
read back.

## A job is a small manifest

```yaml
version: 0
name: hello
entry: hello.py
```

Submit it and read the output back:

```bash
sosie submit job.yaml --server <url> --follow
sosie status <job-id> --server <url>
sosie result <job-id> --server <url>
sosie logs <job-id> --server <url>
```

`--follow` waits for the result; without it you get the job id and can come back later from any
machine.

## What the platform can see

The server routes your job, so it can read the payload you submit, and it stores your results and
logs so it can serve them back to you. It never reads your secret values: a manifest carries
references, and values are injected separately. Do not put secrets in a payload.

## License

MIT
