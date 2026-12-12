"""CLI interface for scim-sanity.

Provides two modes of operation:

1. **Payload validation** (default): ``scim-sanity user.json`` validates a
   SCIM JSON payload against RFC 7643 rules.

2. **Server probe** (subcommand): ``scim-sanity probe <url>`` runs a CRUD
   lifecycle test sequence against a live SCIM server.

Architecture note: The CLI uses a custom ``_SCIMGroup(click.Group)`` class
to allow ``scim-sanity user.json`` (positional file argument) alongside
``scim-sanity probe <url>`` (subcommand).  Standard Click groups don't
support positional args on the group itself because they collide with
subcommand name routing.  ``_SCIMGroup.parse_args()`` detects whether the
first positional token is a known subcommand; if not, it rewrites it as
``--file <arg>`` before delegating to Click's normal parsing.
"""

import sys
import json
from typing import Optional

from .profiles import (
    PROFILES,
    PROFILE_DEVIATIONS,
    PROFILE_COMMANDS,
    PROFILE_REFERENCES,
    PROFILE_INJECTIONS,
)

import click

from . import __version__
from .validator import validate_file, validate_string, SCIMValidator


# ---------------------------------------------------------------------------
# Shared helpers (used by both Click and no-Click paths)
# ---------------------------------------------------------------------------

def _colorize(text: str, color: str) -> str:
    """Apply ANSI color codes.  Returns plain text when stdout is not a TTY."""
    colors = {
        "red": "\033[91m",
        "green": "\033[92m",
        "yellow": "\033[93m",
        "blue": "\033[94m",
        "reset": "\033[0m",
        "bold": "\033[1m",
    }
    if not sys.stdout.isatty():
        return text
    return f"{colors.get(color, '')}{text}{colors['reset']}"


def _print_error(message: str, path: str = "", line: Optional[int] = None):
    """Print a validation error with location context."""
    loc = f" at {path}" if path else ""
    line_info = f" (line {line})" if line else ""
    error_msg = f"❌ {message}{loc}{line_info}"
    print(_colorize(error_msg, "red"))


def _print_success(message: str):
    """Print a success message."""
    print(_colorize(f"✅ {message}", "green"))


def _validate_and_report(data: dict, operation: str = "full", file_path: Optional[str] = None) -> int:
    """Validate SCIM data and print human-readable results.  Returns exit code."""
    validator = SCIMValidator()
    is_valid, errors = validator.validate(data, operation)

    if is_valid:
        resource_type = "PATCH operation" if operation == "patch" else "SCIM resource"
        _print_success(f"Valid {resource_type}")
        return 0
    else:
        print(_colorize(f"\nFound {len(errors)} error(s):\n", "bold"))
        for error in errors:
            _print_error(error.message, error.path, error.line)
        return 1


# ---------------------------------------------------------------------------
# Click-based CLI
# ---------------------------------------------------------------------------

class _SCIMGroup(click.Group):
    """Custom Click group that supports positional file args alongside subcommands.

    Click groups normally don't accept positional arguments because they
    collide with subcommand names.  This class intercepts ``parse_args``
    to detect whether the first positional token is a known subcommand.
    If it isn't, the token is rewritten as ``--file <arg>`` so it routes
    to the default validate behavior instead of failing with
    "Path 'user.json' does not exist" as a subcommand lookup.
    """

    def parse_args(self, ctx, args):
        if args and not args[0].startswith("-") and args[0] not in self.commands:
            args = ["--file", args[0]] + args[1:]
        return super().parse_args(ctx, args)


@click.group(cls=_SCIMGroup, invoke_without_command=True)
@click.option("--file", "file", default=None, type=click.Path(exists=True),
              help="SCIM JSON file to validate", hidden=True)
@click.option("--patch", is_flag=True, help="Validate as PATCH operation")
@click.option("--stdin", "read_stdin", is_flag=True, help="Read JSON from stdin")
@click.version_option(version=__version__)
@click.pass_context
def main(ctx, file: Optional[str], patch: bool, read_stdin: bool):
    """Validate SCIM 2.0 payloads & probe server conformance (RFC 7643/7644).

    Catch SCIM integration bugs before they hit production.

    \b
    Usage:
      scim-sanity <file>              Validate a SCIM resource file
      scim-sanity --patch <file>      Validate a SCIM PATCH operation file
      scim-sanity --stdin             Read JSON from stdin
      scim-sanity probe <url>         Probe a SCIM server for conformance
      scim-sanity profiles            List server profiles (Entra, FortiAuthenticator, etc.)
      scim-sanity profiles <name>     Show deviations and recommended command for a profile
    """
    # If a subcommand (e.g. "probe") was invoked, skip default validation
    if ctx.invoked_subcommand is not None:
        return

    operation = "patch" if patch else "full"

    if read_stdin:
        try:
            json_str = sys.stdin.read()
            data = json.loads(json_str)
            exit_code = _validate_and_report(data, operation)
            sys.exit(exit_code)
        except json.JSONDecodeError as e:
            _print_error(f"Invalid JSON: {e}")
            sys.exit(1)
        except Exception as e:
            _print_error(f"Error: {e}")
            sys.exit(1)
    elif file:
        try:
            with open(file, "r", encoding="utf-8") as f:
                data = json.load(f)
            exit_code = _validate_and_report(data, operation, file)
            sys.exit(exit_code)
        except FileNotFoundError:
            _print_error(f"File not found: {file}")
            sys.exit(1)
        except json.JSONDecodeError as e:
            _print_error(f"Invalid JSON: {e}")
            sys.exit(1)
        except Exception as e:
            _print_error(f"Error: {e}")
            sys.exit(1)
    else:
        click.echo(ctx.get_help())
        sys.exit(1)


@main.command()
@click.argument("url")
@click.option("--token", default=None, help="Bearer token for authentication")
@click.option("--username", default=None, help="Username for basic auth")
@click.option("--password", default=None, help="Password for basic auth")
@click.option("--tls-no-verify", is_flag=True, help="Skip TLS certificate verification")
@click.option("--skip-cleanup", is_flag=True, help="Leave test resources on the server")
@click.option("--json-output", is_flag=True, help="Output results as JSON")
@click.option("--resource", default=None, help="Test a specific resource type (User, Group, Agent, AgenticApplication)")
@click.option(
    "--strict/--compat",
    default=True,
    help="Strict (default) or compat mode (downgrades common real-world RFC deviations to warnings; see 'scim-sanity profiles <name>')",
)
@click.option("--i-accept-side-effects", is_flag=True, help="Acknowledge that probe creates/deletes resources on target server")
@click.option("--timeout", default=30, type=int, help="Per-request timeout in seconds")
@click.option("--proxy", default=None, help="HTTP/HTTPS proxy URL. scim-sanity does not inherit HTTPS_PROXY/HTTP_PROXY env vars — pass this flag explicitly if your target requires a proxy.")
@click.option("--ca-bundle", default=None, type=click.Path(exists=True), help="Path to custom CA certificate bundle")
@click.option("--profile", default=None, type=click.Choice(list(PROFILES.keys())),
              help="Named server profile (may inject required fields and/or document known deviations; see 'scim-sanity profiles <name>').")
@click.option("--extra-user-fields", default=None,
              help='Extra JSON fields merged into user creation payloads, e.g. \'{"password":"secret"}\'')
@click.option("--user-domain", default=None,
              help="Domain for generated userNames (e.g. example.com). Required for servers that validate userName domains.")
def probe(url, token, username, password, tls_no_verify, skip_cleanup,
          json_output, resource, strict, i_accept_side_effects, timeout,
          proxy, ca_bundle, profile, extra_user_fields, user_domain):
    """Probe a live SCIM server for RFC 7643/7644 conformance.

    Runs a 7-phase CRUD lifecycle test sequence against the server at URL.
    Each phase tests a specific aspect of RFC conformance against real HTTP
    traffic — no mocking.

    WARNING: This command creates, modifies, and deletes real resources
    on the target server.  You must pass --i-accept-side-effects to proceed.

    \b
    Test sequence:
      1. Discovery         GET /ServiceProviderConfig, /Schemas, /ResourceTypes
                           RFC 7644 §4 — server must implement discovery endpoints
      2. User lifecycle    POST→GET→PUT→PATCH(active=false)→DELETE→GET(404)
                           RFC 7644 §3.3/§3.4.1/§3.5.1/§3.6 — full CRUD + Content-Type,
                           Location header, id, meta.created, meta.lastModified
      3. Group lifecycle   Same pattern + PATCH add/remove members
                           RFC 7644 §3.3, RFC 7643 §4.2
      4. Agent lifecycle   Same pattern — skipped if server does not advertise support
                           draft-abbey-scim-agent-extension-00
      5. AgenticApp        Same pattern — skipped if server does not advertise support
                           draft-abbey-scim-agent-extension-00
      6. Search            GET /Users ListResponse, filter query, pagination,
                           count=0 boundary — RFC 7644 §3.4.2, §8.1
      7. Error handling    GET nonexistent (expect 404), POST invalid body (expect 400),
                           POST missing required field (expect 400) — RFC 7644 §3.12

    \b
    Examples:
      scim-sanity probe https://example.com/scim/v2 --token <token> --i-accept-side-effects
      scim-sanity probe <url> --token <token> --tls-no-verify --i-accept-side-effects
      scim-sanity probe <url> --token <token> --compat --i-accept-side-effects
      scim-sanity probe <url> --token <token> --resource Agent --i-accept-side-effects
    """
    from .probe.runner import run_probe

    parsed_extra_user_fields = None
    if extra_user_fields:
        try:
            parsed_extra_user_fields = json.loads(extra_user_fields)
        except json.JSONDecodeError as e:
            click.echo(f"Error: --extra-user-fields is not valid JSON: {e}", err=True)
            sys.exit(1)

    exit_code = run_probe(
        url,
        token=token,
        username=username,
        password=password,
        tls_no_verify=tls_no_verify,
        skip_cleanup=skip_cleanup,
        json_output=json_output,
        resource_filter=resource,
        strict=strict,
        accept_side_effects=i_accept_side_effects,
        timeout=timeout,
        proxy=proxy,
        ca_bundle=ca_bundle,
        profile=profile,
        extra_user_fields=parsed_extra_user_fields,
        user_domain=user_domain,
    )
    sys.exit(exit_code)


@main.command()
@click.argument("profile_name", required=False, default=None, metavar="[PROFILE]")
def profiles(profile_name: Optional[str]):
    """Show known SCIM server profiles and their deviations.

    \b
    Usage:
      scim-sanity profiles              List all available profiles
      scim-sanity profiles entra        Show full details for the 'entra' profile
    """
    if profile_name is None:
        # List all profiles
        click.echo(_colorize("Available profiles:", "bold"))
        click.echo()
        for name, description in PROFILES.items():
            click.echo(f"  {_colorize(name, 'blue'):<30}  {description}")
        click.echo()
        click.echo(f"Use '{_colorize('scim-sanity profiles <name>', 'bold')}' for details.")
        return

    if profile_name not in PROFILES:
        click.echo(
            _colorize(f"Unknown profile '{profile_name}'. ", "red")
            + f"Available profiles: {', '.join(PROFILES.keys())}",
            err=True,
        )
        sys.exit(1)

    description = PROFILES[profile_name]
    deviations = PROFILE_DEVIATIONS.get(profile_name, [])
    command = PROFILE_COMMANDS.get(profile_name, "")
    references = PROFILE_REFERENCES.get(profile_name, [])

    # Header
    title = f"{description}"
    click.echo()
    click.echo(_colorize(title, "bold"))
    click.echo(_colorize("=" * len(title), "bold"))
    click.echo()

    # Recommended command
    if command:
        click.echo(_colorize("Recommended command:", "blue"))
        for line in command.splitlines():
            click.echo(f"  {line}")
        click.echo()

    # Payload injections (request-side accommodations)
    injections = PROFILE_INJECTIONS.get(profile_name, [])
    click.echo(_colorize("Payload injections:", "blue"))
    if injections:
        for item in injections:
            click.echo(f"  - {item}")
    else:
        click.echo("  - None")
    click.echo()

    # Known deviations
    if deviations:
        click.echo(_colorize(f"Known RFC deviations ({len(deviations)}):", "blue"))
        click.echo()
        for i, dev in enumerate(deviations, 1):
            click.echo(f"  {_colorize(f'[{i}]', 'yellow')} {dev['description']}")
            click.echo(f"       RFC:  {dev['rfc']}")
            click.echo(f"       Fix:  {dev['recommendation']}")
            click.echo()

    # References
    if references:
        click.echo(_colorize("References:", "blue"))
        for ref in references:
            click.echo(f"  {ref}")
        click.echo()


@main.command()
@click.option("--port", default=8000, type=int, show_default=True, help="Port to listen on")
@click.option("--host", default="127.0.0.1", show_default=True, help="Host to bind to")
def web(port: int, host: str):
    """Start the scim-sanity web GUI.

    Requires the [web] optional dependencies:
      pip install 'scim-sanity[web]'
    """
    try:
        import uvicorn
    except ImportError:
        click.echo(
            "The web GUI requires additional dependencies.\n"
            "Install them with:  pip install 'scim-sanity[web]'",
            err=True,
        )
        sys.exit(1)

    click.echo(f"Starting scim-sanity web GUI at http://{host}:{port}")
    uvicorn.run("scim_sanity.api:app", host=host, port=port, reload=False)


if __name__ == "__main__":
    main()
