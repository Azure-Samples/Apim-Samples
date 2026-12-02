"""Module providing utility functions.

Autoreload: reload_conditional
Function and method edits reload. Recreate helpers after constructor changes; deployment outputs are not recomputed.
"""

import ast
import base64
import json
import os
import secrets
import string
import subprocess
import sys
import tempfile
import time
import warnings
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Tuple

# APIM Samples imports
import azure_resources as az
import model_preflight
from apimrequests import ApimRequests
from apimtypes import APIM_SKU, HTTP_VERB, INFRASTRUCTURE, Endpoints, Output, find_project_root, get_project_root
from bicep_deployment import create_bicep_deployment_group, create_bicep_deployment_group_for_sample, get_deployment_failure_message
from policy_files import determine_policy_path, determine_shared_policy_path, read_and_modify_policy_xml, read_policy_xml
from console import print_error, print_info, print_message, print_ok, print_plain, print_secret, print_val, print_warning
from IPython import get_ipython

# Preserve the full historical wildcard-import namespace, including imported names.
__all__ = [
    'APIM_SKU',
    'Any',
    'ApimRequests',
    'Endpoints',
    'HTTP_VERB',
    'INFRASTRUCTURE',
    'InfrastructureNotebookHelper',
    'NotebookHelper',
    'Output',
    'Path',
    'SampleDeploymentContext',
    'Sequence',
    'Tuple',
    'ast',
    'az',
    'base64',
    'build_infrastructure_tags',
    'create_bicep_deployment_group',
    'create_bicep_deployment_group_for_sample',
    'dataclass',
    'determine_policy_path',
    'determine_shared_policy_path',
    'does_infrastructure_exist',
    'enable_module_autoreload',
    'find_project_root',
    'generate_signing_key',
    'get_deployment_failure_message',
    'get_endpoint',
    'get_ipython',
    'get_json',
    'get_project_root',
    'json',
    'model_preflight',
    'os',
    'print_error',
    'print_info',
    'print_message',
    'print_ok',
    'print_plain',
    'print_secret',
    'print_val',
    'print_warning',
    'read_and_modify_policy_xml',
    'read_policy_xml',
    'secrets',
    'string',
    'subprocess',
    'sys',
    'tempfile',
    'time',
    'validate_http_verb',
    'validate_infrastructure',
    'validate_sku',
    'wait_for_apim_blob_permissions',
    'warnings',
]

# Configure warning filter to suppress IPython exit warnings
warnings.filterwarnings(
    'ignore',
    message=r"To exit: use 'exit', 'quit', or Ctrl-D\.",
    category=UserWarning,
    module=r'IPython\.core\.interactiveshell',
)


# ------------------------------
#    HELPER FUNCTIONS
# ------------------------------


def enable_module_autoreload(*module_names: str) -> bool:
    """Reload selected Python modules before a notebook cell only when their files change.

    Uses IPython's selective autoreload mode. Register modules after their folders have
    been added to ``sys.path``. This preserves notebook variables and deployed-resource
    context while allowing edits to pure-Python helper modules to take effect.

    Args:
        module_names: Importable module names to watch, such as ``dynamic_cors_helpers``.

    Returns:
        True when selective autoreload was configured, or False outside IPython.
    """
    if not module_names:
        raise ValueError('At least one module name is required for autoreload.')

    unique_module_names = tuple(dict.fromkeys(module_names))
    for module_name in unique_module_names:
        if not module_name or module_name.strip() != module_name or not all(part.isidentifier() for part in module_name.split('.')):
            raise ValueError(f'Invalid module name for autoreload: {module_name!r}')

    shell = get_ipython()
    if shell is None:
        print_warning('Module autoreload is available only in an IPython or Jupyter session.')
        return False

    shell.extension_manager.load_extension('autoreload')
    shell.run_line_magic('autoreload', '1')
    for module_name in unique_module_names:
        shell.run_line_magic('aimport', module_name)

    print_info(f'Watching for Python changes: {", ".join(unique_module_names)}')
    return True


def build_infrastructure_tags(infrastructure: str | INFRASTRUCTURE, custom_tags: dict | None = None) -> dict:
    """
    Build standard tags for infrastructure resource groups, including required 'infrastructure' tag.

    Args:
        infrastructure (str | INFRASTRUCTURE): The infrastructure type/name.
        custom_tags (dict, optional): Additional custom tags to include.

    Returns:
        dict: Combined tags dictionary with standard and custom tags.
    """

    # Convert infrastructure enum to string value if needed
    if hasattr(infrastructure, 'value'):
        infra_name = infrastructure.value
    else:
        infra_name = str(infrastructure)

    # Build standard tags - only include infrastructure tag
    tags = {'infrastructure': infra_name}

    # Add custom tags if provided
    if custom_tags:
        tags.update(custom_tags)

    return tags


# ------------------------------
#    CLASSES
# ------------------------------


@dataclass(frozen=True)
class SampleDeploymentContext:
    """Common outputs produced by every sample deployment."""

    apim_name: str
    apim_gateway_url: str
    apis: list[dict[str, Any]]


@dataclass(frozen=True)
class _InfrastructureOption:
    """One numbered choice in the infrastructure selection menu."""

    infrastructure: INFRASTRUCTURE
    index: int | None
    create_new: bool = False


class InfrastructureNotebookHelper:
    """
    Helper class for managing infrastructure notebooks.
    Provides methods to execute infrastructure creation notebooks and handle outputs.
    """

    # ------------------------------
    #    CONSTRUCTOR
    # ------------------------------

    def __init__(
        self,
        rg_location: str,
        deployment: INFRASTRUCTURE,
        index: int,
        apim_sku: APIM_SKU,
        use_strict_nsg: bool = False,
    ):
        """
        Initialize the InfrastructureNotebookHelper.

        Args:
            rg_location (str): Azure region for deployment.
            deployment (INFRASTRUCTURE): Infrastructure type to deploy.
            index (int): Index for multi-instance deployments.
            apim_sku (APIM_SKU): SKU for API Management service.
            use_strict_nsg (bool): Whether to deploy strict NSGs for supported infrastructures.
        """

        self.rg_location = rg_location
        self.deployment = deployment
        self.index = index
        self.apim_sku = apim_sku
        self.use_strict_nsg = use_strict_nsg

        print_message('Initializing Infrastructure Notebook Helper with the following parameters:', blank_above=True, blank_below=True)
        print_val('Location', self.rg_location)
        print_val('Infrastructure', self.deployment.value)
        print_val('Index', self.index)
        print_val('APIM SKU', self.apim_sku.value)
        print_val('Use strict NSGs', self.use_strict_nsg)

    # ------------------------------
    #    PUBLIC METHODS
    # ------------------------------

    def create_infrastructure(self, bypass_infrastructure_check: bool = False, allow_update: bool = True) -> None:
        """
        Create infrastructure by executing the appropriate creation script.

        Args:
            bypass_infrastructure_check (bool): Skip infrastructure existence check. Defaults to False.
            allow_update (bool): Allow infrastructure updates when infrastructure already exists. Defaults to True.

        Returns:
            None: Method either succeeds or exits the program with SystemExit.
        """

        try:
            # For high-cost SKUs, require explicit cost acknowledgement before proceeding
            if self.apim_sku.requires_cost_acknowledgement():
                try:
                    if not _prompt_for_high_cost_sku_acknowledgement(self.apim_sku):
                        print_error('Infrastructure deployment cancelled by user.')
                        raise SystemExit('User cancelled deployment')
                except (KeyboardInterrupt, EOFError) as exc:  # pragma: no cover
                    raise SystemExit('User cancelled deployment') from exc

            # For infrastructure notebooks, check if update is allowed and handle user choice
            if allow_update:
                rg_name = az.get_infra_rg_name(self.deployment, self.index)
                if az.does_resource_group_exist(rg_name):
                    # Infrastructure exists, show update dialog
                    try:
                        should_proceed, new_index = _prompt_for_infrastructure_update(rg_name)
                        if new_index is not None:
                            # User selected option 2: Use a different index
                            print_plain(f'🔄 Retrying infrastructure creation with index {new_index}...')
                            self.index = new_index
                            # Recursively call create_infrastructure with the new index
                            return self.create_infrastructure(bypass_infrastructure_check, allow_update)

                        if not should_proceed:  # pragma: no cover
                            print_error('Infrastructure deployment cancelled by user.')
                            raise SystemExit('User cancelled deployment')
                    except (KeyboardInterrupt, EOFError) as exc:  # pragma: no cover
                        raise SystemExit('User cancelled deployment') from exc

            # Check infrastructure existence for the normal flow
            infrastructure_exists = az.does_resource_group_exist(az.get_infra_rg_name(self.deployment, self.index)) if not allow_update else False

            if bypass_infrastructure_check or not infrastructure_exists:
                # Map infrastructure types to their folder names
                infra_folder_map = {
                    INFRASTRUCTURE.SIMPLE_APIM: 'simple-apim',
                    INFRASTRUCTURE.AFD_APIM_PE: 'afd-apim-pe',
                    INFRASTRUCTURE.APIM_ACA: 'apim-aca',
                    INFRASTRUCTURE.APPGW_APIM_PE: 'appgw-apim-pe',
                    INFRASTRUCTURE.APPGW_APIM: 'appgw-apim',
                }

                infra_folder = infra_folder_map.get(self.deployment)
                if not infra_folder:
                    print_error(f'Unsupported infrastructure type: {self.deployment.value}')
                    raise SystemExit(1)

                # Build the command to call the infrastructure creation script
                cmd_args = [
                    sys.executable,
                    os.path.join(find_project_root(), 'infrastructure', infra_folder, 'create_infrastructure.py'),
                    '--location',
                    self.rg_location,
                    '--index',
                    str(self.index),
                    '--sku',
                    str(self.apim_sku.value),
                ]

                if self.use_strict_nsg:
                    cmd_args.append('--use-strict-nsg')

                # Execute the infrastructure creation script with real-time output streaming and UTF-8 encoding to handle Unicode characters properly
                project_root = find_project_root()

                with subprocess.Popen(
                    cmd_args,
                    cwd=project_root,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                    universal_newlines=True,
                    encoding='utf-8',
                    errors='replace',
                ) as process:
                    try:
                        # Stream output in real-time
                        for line in process.stdout:
                            print_plain(line.rstrip())
                    except Exception as e:
                        print_plain(f'Error reading subprocess output: {e}')

                    # Wait for process to complete
                    process.wait()

                    if process.returncode:
                        raise SystemExit(1)

            return True

        except (KeyboardInterrupt, EOFError):  # pragma: no cover
            print_error('\nInfrastructure deployment cancelled by user.')
            return False
        except Exception as e:  # pragma: no cover
            print_error(f'Infrastructure deployment failed with error: {e}')
            raise SystemExit(1) from e


class NotebookHelper:
    """
    Helper class for managing sample notebook deployments and infrastructure interaction.
    """

    # ------------------------------
    #    CONSTRUCTOR
    # ------------------------------

    def __init__(
        self,
        sample_folder: str,
        rg_name: str,
        rg_location: str,
        deployment: INFRASTRUCTURE,
        supported_infrastructures: list[INFRASTRUCTURE] | None = None,
        use_jwt: bool = False,
        index: int = 1,
        is_debug: bool = False,
        apim_sku: APIM_SKU = APIM_SKU.BASICV2,
    ):
        """
        Initialize the NotebookHelper with sample configuration and infrastructure details.

        Args:
            sample_folder (str): The name of the sample folder.
            rg_name (str): The name of the resource group associated with the notebook.
            rg_location (str): The Azure region for deployment.
            deployment (INFRASTRUCTURE): The infrastructure type to use.
            supported_infrastructures (list[INFRASTRUCTURE] | None): List of supported infrastructure types.
                Defaults to the selected deployment when omitted.
            use_jwt (bool): Whether to generate JWT tokens. Defaults to False.
            index (int): Index for multi-instance deployments. Defaults to 1.
            is_debug (bool): Whether to enable debug mode. Defaults to False.
        """

        if supported_infrastructures is None:
            supported_infrastructures = [deployment]

        self.sample_folder = sample_folder
        self.rg_name = rg_name
        self.rg_location = rg_location
        self.deployment = deployment
        self.supported_infrastructures = list(supported_infrastructures)
        self.use_jwt = use_jwt
        self.index = index
        self.is_debug = is_debug
        self.apim_sku = apim_sku
        self._infrastructure_selection_completed = False
        self.deployment_outputs: Output | None = None

        validate_infrastructure(deployment, self.supported_infrastructures)

        if use_jwt:
            self._create_jwt()

    # ------------------------------
    #    PRIVATE METHODS
    # ------------------------------

    def _create_jwt(self) -> None:
        """Create JWT signing key and values for the sample."""

        # Set up the signing key for the JWT policy
        self.jwt_key_name = f'JwtSigningKey-{self.sample_folder}-{int(time.time())}'
        self.jwt_key_value, self.jwt_key_value_bytes_b64 = generate_signing_key()
        print_secret('JWT key value', self.jwt_key_value)  # used to create the signed JWT token
        print_secret('JWT key value (base64)', self.jwt_key_value_bytes_b64)  # used in the validate-jwt policy

    def _get_current_index(self) -> int | None:
        """
        Extract the index from the current resource group name.

        Returns:
            int | None: The index if it exists, None otherwise.
        """

        prefix = f'apim-infra-{self.deployment.value}'

        if self.rg_name == prefix:
            return None

        if self.rg_name.startswith(f'{prefix}-'):
            try:
                index_str = self.rg_name[len(f'{prefix}-') :]
                return int(index_str)
            except ValueError:
                return None

        return None

    def _clean_up_jwt(self, apim_name: str) -> None:
        """Clean up old JWT signing keys after successful deployment."""

        # Clean up old JWT signing keys after successful deployment
        if not az.cleanup_old_jwt_signing_keys(apim_name, self.rg_name, self.jwt_key_name):
            print_warning('JWT key cleanup failed, but deployment was successful. Old keys may need manual cleanup.')

    def _build_infrastructure_options(self, available: list[tuple[INFRASTRUCTURE, int | None]]) -> list[_InfrastructureOption]:
        """Build stable menu choices without prompting or querying Azure."""
        existing = sorted(available, key=lambda item: (item[0].value, item[1] if item[1] is not None else 0))

        return [
            _InfrastructureOption(self.deployment, self._get_current_index(), create_new=True),
            *[_InfrastructureOption(infra, index) for infra, index in existing],
        ]

    @staticmethod
    def _format_infrastructure_row(number: int | str, infrastructure: str, index: int | str, rg_name: str, location: str | None) -> str:
        """Format one selection-table row, optionally including its location."""
        row = f'     {number:>3} {infrastructure:<20} {index:>8} {rg_name:<35}'

        return f'{row} {location:<15}' if location is not None else row

    def _print_infrastructure_table_header(self, include_location: bool) -> None:
        """Print the same headings for new and existing infrastructure tables."""
        print_plain(self._format_infrastructure_row('#', 'Infrastructure', 'Index', 'Resource Group', 'Location' if include_location else None))
        print_plain(self._format_infrastructure_row('-' * 3, '-' * 20, '-' * 8, '-' * 35, '-' * 15 if include_location else None))

    def _display_infrastructure_options(self, options: list[_InfrastructureOption], desired_rg_name: str) -> None:
        """Render choices while querying locations only when explicitly enabled."""
        include_location = os.getenv('APIM_TEST_QUERY_RG_LOCATION', 'False') == 'True'
        print_info(f'Found {len(options) - 1} existing infrastructure(s). You can either create a new one or select an existing one.')
        print_plain('\n   Create a NEW infrastructure:\n')
        self._print_infrastructure_table_header(include_location)
        desired_index = options[0].index
        print_plain(self._format_infrastructure_row(1, self.deployment.value, desired_index if desired_index is not None else 'N/A', desired_rg_name, self.rg_location if include_location else None))
        print_plain('\n   Or select an EXISTING infrastructure:\n')
        self._print_infrastructure_table_header(include_location)
        for number, option in enumerate(options[1:], start=2):
            rg_name = az.get_infra_rg_name(option.infrastructure, option.index)
            location = az.get_resource_group_location(rg_name) if include_location else None
            print_plain(self._format_infrastructure_row(number, option.infrastructure.value, option.index if option.index is not None else 'N/A', rg_name, location))

    def _create_new_infrastructure(self, announcement_prefix: str = '') -> tuple[INFRASTRUCTURE | None, int | None]:
        """Run the shared creation path for automatic and interactive choices."""
        selected_index = self._get_current_index()
        index_suffix = f' (index: {selected_index})' if selected_index is not None else ''
        print_info(f'{announcement_prefix}Creating new infrastructure: {self.deployment.value}{index_suffix}')
        helper = InfrastructureNotebookHelper(self.rg_location, self.deployment, selected_index, self.apim_sku)
        if helper.create_infrastructure(True):
            print_ok(f'Successfully created infrastructure: {self.deployment.value}{index_suffix}')
            return self.deployment, selected_index

        print_error('Failed to create infrastructure.')
        return None, None

    def _prompt_for_infrastructure_selection(self, options: list[_InfrastructureOption]) -> tuple[INFRASTRUCTURE | None, int | None]:
        """Validate input until the user chooses a new/existing instance or exits."""
        while True:
            try:
                choice = input(f'Select infrastructure (1-{len(options)}): ').strip()

                if not choice:
                    print_warning('No infrastructure selected. Exiting.')
                    return None, None

                choice_idx = int(choice) - 1

                if 0 <= choice_idx < len(options):
                    option = options[choice_idx]
                    if option.create_new:
                        return self._create_new_infrastructure()

                    index_suffix = f' (index: {option.index})' if option.index is not None else ''
                    print_ok(f'Selected existing: {option.infrastructure.value}{index_suffix}')
                    return option.infrastructure, option.index
                else:
                    print_error(f'Invalid choice. Please enter a number between 1 and {len(options)}.')

            except ValueError:
                print_error('Invalid input. Please enter a number.')

    def _query_and_select_infrastructure(self) -> tuple[INFRASTRUCTURE | None, int | None]:
        """Discover supported instances and coordinate the existing selection flow."""
        print_plain('Querying for available infrastructures...\n')
        available = []
        for infra in self.supported_infrastructures:
            available.extend(az.find_infrastructure_instances(infra))

        desired_rg_name = az.get_infra_rg_name(self.deployment, self._get_current_index())
        if any(az.get_infra_rg_name(infra, index) == desired_rg_name for infra, index in available):
            print_ok(f'Found desired infrastructure: {self.deployment.value} with resource group {desired_rg_name}')
            return self.deployment, self._get_current_index()

        if not available:
            print_warning('No existing supported infrastructures found.')
            print_info(f'Automatically proceeding to create new infrastructure: {self.deployment.value}')
            return self._create_new_infrastructure()

        options = self._build_infrastructure_options(available)
        self._display_infrastructure_options(options, desired_rg_name)
        print_plain('')
        if os.getenv('APIM_SAMPLES_INFRA_CREATION_BEHAVIOR', 'ask-always').lower() == 'create-new-always':
            return self._create_new_infrastructure('APIM_SAMPLES_INFRA_CREATION_BEHAVIOR=create-new-always: ')

        return self._prompt_for_infrastructure_selection(options)

    # ------------------------------
    #    PUBLIC METHODS
    # ------------------------------

    def deploy_sample(
        self,
        bicep_parameters: dict,
        *,
        migrate_diagnostics: bool = True,
        require_existing_infrastructure: bool = False,
        model_deployments: Sequence[model_preflight.ModelDeployment] = (),
    ) -> Output:
        """
        Deploy a sample with infrastructure auto-detection and selection.

        Args:
            bicep_parameters (dict): Parameters for the Bicep template deployment.
            migrate_diagnostics (bool): Migrate legacy diagnostic settings before deployment. Defaults to True.
            require_existing_infrastructure (bool): Refuse infrastructure selection or creation if the resource group is missing.
            model_deployments: Explicit model creation requirements, checked before any infrastructure or sample mutation.

        Returns:
            Output: The deployment result.
        """

        model_preflight.ensure_model_deployments(model_deployments)

        # Check infrastructure availability and let user select or create
        print_plain('Checking desired infrastructure availability...\n')
        print_plain(f'   Infrastructure : {self.deployment.value}')
        print_plain(f'   Index          : {self.index}')
        print_plain(f'   Resource group : {self.rg_name}\n')

        # Call the resource group existence check only once
        rg_exists = az.does_resource_group_exist(self.rg_name)
        infrastructure_available = rg_exists
        if require_existing_infrastructure and not rg_exists:
            raise SystemExit('This sample requires the approved existing infrastructure; no selection or creation is allowed.')

        # If the desired infrastructure doesn't exist, use the interactive selection process
        if not rg_exists:
            print_info('Desired infrastructure does not exist.\n')

            # Check if this helper has already completed infrastructure selection.
            if not self._infrastructure_selection_completed:
                # Use the NotebookHelper's infrastructure selection process
                selected_deployment, selected_index = self._query_and_select_infrastructure()

                if selected_deployment is None:
                    raise SystemExit(1)

                # Update the notebook helper with the selected infrastructure
                self.deployment = selected_deployment
                self.index = selected_index
                self.rg_name = az.get_infra_rg_name(self.deployment, self.index)
                self._infrastructure_selection_completed = True
                infrastructure_available = True

                # Verify the updates were applied correctly
                print_plain('📝 Updated infrastructure variables')
            else:
                print_ok('Infrastructure selection already completed in this session')
        else:
            print_ok('Desired infrastructure already exists, proceeding with sample deployment')

        # Deploy the sample APIs to the selected infrastructure
        print_plain('\n------------------------------------------------')
        print_plain('\nSAMPLE DEPLOYMENT')
        print_plain('\nDeploying sample to:\n')
        print_plain(f'   Infrastructure : {self.deployment.value}')
        print_plain(f'   Index          : {self.index}')
        print_plain(f'   Resource group : {self.rg_name}\n')

        if infrastructure_available and migrate_diagnostics:
            az.migrate_legacy_apim_diagnostic_settings(self.rg_name)

        # Execute the deployment using the utility function that handles working directory management
        output = create_bicep_deployment_group_for_sample(
            self.sample_folder,
            self.rg_name,
            self.rg_location,
            bicep_parameters,
            is_debug=self.is_debug,
        )

        # Print a deployment summary, if successful; otherwise, exit with an error
        if output.success:
            self.deployment_outputs = output
            if self.use_jwt:
                apim_name = output.get('apimServiceName')
                self._clean_up_jwt(apim_name)

            print_ok('Deployment succeeded', blank_above=True)
        else:
            raise SystemExit('Deployment failed')

        return output

    def get_deployment_context(self, output: Output | None = None) -> SampleDeploymentContext:
        """Return validated common outputs from a successful sample deployment."""

        deployment_output = output or self.deployment_outputs
        if deployment_output is None:
            raise RuntimeError('No sample deployment output is available. Run deploy_sample() first or pass an Output instance.')
        if not deployment_output.success:
            raise RuntimeError('Cannot create a deployment context from a failed sample deployment.')

        apim_name = deployment_output.get('apimServiceName', suppress_logging=True)
        apim_gateway_url = deployment_output.get('apimResourceGatewayURL', suppress_logging=True)
        apis = deployment_output.getJson('apiOutputs', suppress_logging=True)

        missing_outputs = [
            name
            for name, value in (
                ('apimServiceName', apim_name),
                ('apimResourceGatewayURL', apim_gateway_url),
                ('apiOutputs', apis),
            )
            if value is None
        ]
        if missing_outputs:
            raise ValueError(f'Missing required sample deployment output(s): {", ".join(missing_outputs)}')
        if not isinstance(apis, list) or not all(isinstance(api, dict) for api in apis):
            raise TypeError("Sample deployment output 'apiOutputs' must be a list of objects.")

        return SampleDeploymentContext(apim_name=apim_name, apim_gateway_url=apim_gateway_url, apis=apis)

    def create_apim_requests(
        self,
        apim_gateway_url: str,
        subscription_key: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> ApimRequests:
        """Create an APIM request client for the helper's selected infrastructure."""

        endpoint_url, request_headers, allow_insecure_tls = get_endpoint(self.deployment, self.rg_name, apim_gateway_url)
        merged_headers = request_headers.copy() if request_headers else {}
        if headers:
            merged_headers.update(headers)

        return ApimRequests(
            endpoint_url,
            subscription_key,
            merged_headers or None,
            allowInsecureTls=allow_insecure_tls,
        )

    def wait_for_kql(
        self,
        resource_id: str,
        kql_query: str,
        *,
        api_path: str = '/api/query',
        api_version: str = '2020-08-01',
        schedule: list[int] | None = None,
        progress_label: str = 'rows',
        sleep: Any = None,
    ) -> tuple[bool, Any | None, list[list[Any]]]:
        """
        Poll a Log Analytics workspace or Application Insights component with a
        KQL query until at least one result row is returned, or the schedule expires.

        The method writes the query body to a temporary JSON file and invokes
        ``az rest --method POST --body @<file>`` so that pipe-character KQL
        operators are not mangled by the shell on Windows.

        Args:
            resource_id (str): The ARM resource ID of the workspace or component
                (no leading scheme; e.g. ``/subscriptions/<sub>/resourceGroups/...``).
            kql_query (str): The KQL query body to send.
            api_path (str): Sub-path appended to the resource ID for the query
                endpoint. Defaults to ``/api/query`` (Log Analytics). Use
                ``/query`` for Application Insights.
            api_version (str): Query API version. Defaults to ``2020-08-01``
                (Log Analytics). Use ``2018-04-20`` for Application Insights.
            schedule (list[int] | None): Sleep-before-attempt seconds for each
                poll. The first element is typically ``0`` for an immediate
                first attempt. Defaults to ``[0] + [30] * 8`` (~4 min cap).
            progress_label (str): Noun used in progress messages
                (e.g. ``'log entries'``, ``'metric entries'``).
            sleep (Callable[[float], None] | None): Injection point for the
                sleep function. Defaults to ``time.sleep``. Tests pass a stub
                to avoid real waits.

        Returns:
            tuple[bool, Output | None, list[list[Any]]]: A tuple of
                ``(found, last_result, rows)``. ``found`` is ``True`` when at
                least one row was returned by the query. ``last_result`` is the
                final ``Output`` returned by ``azure_resources.run`` (``None``
                if the schedule was empty). ``rows`` is the row list from the
                first table of the final response (empty list when not found).
        """

        if schedule is None:
            schedule = [0] + [30] * 8  # ~4 min cap, post-warm pipeline

        sleep_fn = sleep if sleep is not None else time.sleep

        body = json.dumps({'query': kql_query})

        # Write the query body to a temp file so that '|' characters in KQL
        # are not interpreted by the shell.
        tmp = Path(_write_temp_json(body))

        url = f'https://management.azure.com{resource_id}{api_path}?api-version={api_version}'
        cmd = f'az rest --method POST --url "{url}" --body @{tmp} -o json'

        found = False
        result = None
        rows: list[list[Any]] = []
        elapsed_s = 0
        total_s = sum(schedule)

        try:
            for sleep_s in schedule:
                if sleep_s:
                    sleep_fn(sleep_s)
                    elapsed_s += sleep_s

                # Disable az.run's inner retry: this method is itself a polling
                # loop, and during the warm-up window the workspace returns
                # WorkspaceNotFoundError / 429 / 503 — those are *expected*
                # transient states, not command failures. Letting az.run also
                # retry would add a 5s backoff and a misleading
                # "Command failed (attempt 1/2)" warning on every poll tick.
                result = az.run(cmd, retries=0)

                if not result.success:
                    # Treat early-lifecycle / transient errors as "keep polling".
                    # Newly created Log Analytics workspaces and Application Insights
                    # components routinely return WorkspaceNotFoundError or 429/503
                    # for several minutes after deployment even though the ARM
                    # resource is already visible. Breaking on the first failure
                    # would surface a misleading hard error in that window.
                    transient_markers = (
                        'WorkspaceNotFoundError',
                        'WorkspaceNotAccessible',
                        'PathApiNotFound',
                        '"code":"429"',
                        '"code":"503"',
                    )
                    if any(marker in (result.text or '') for marker in transient_markers):
                        remaining = max(0, total_s - elapsed_s)
                        if remaining <= 0:
                            print_error(f'Query failed: {result.text[:300]}')
                            break
                        print_info(f'  Workspace not yet queryable at ~{elapsed_s}s ({remaining}s remaining)')
                        continue
                    print_error(f'Query failed: {result.text[:300]}')
                    break

                rows = _extract_kql_rows(result.json_data)
                if rows:
                    label = _singularize(progress_label) if len(rows) == 1 else progress_label
                    print_ok(f'Found {len(rows)} {label} (after ~{elapsed_s}s)')
                    found = True
                    break

                remaining = max(0, total_s - elapsed_s)
                if remaining <= 0:
                    break
                print_info(f'  No {progress_label} yet at ~{elapsed_s}s ({remaining}s remaining)')
        finally:
            tmp.unlink(missing_ok=True)

        return found, result, rows


# ------------------------------
#    PRIVATE METHODS
# ------------------------------


def _write_temp_json(body: str) -> str:
    """Write a JSON body to a NamedTemporaryFile and return its path."""

    with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False, encoding='utf-8') as f:
        f.write(body)
        return f.name


def _singularize(word: str) -> str:
    """
    Return the singular form of a simple English plural noun used as a
    progress label (e.g. ``'entries' -> 'entry'``, ``'rows' -> 'row'``).
    Falls back to the input when no rule applies.
    """

    if not word:
        return word
    # Handle multi-word labels by singularizing only the last token
    # (e.g. 'log entries' -> 'log entry', 'breakdown rows' -> 'breakdown row').
    head, _, tail = word.rpartition(' ')
    last = tail or word
    if last.endswith('ies') and len(last) > 3:
        last = last[:-3] + 'y'
    elif last.endswith('ses') or last.endswith('xes'):
        last = last[:-2]
    elif last.endswith('s') and not last.endswith('ss'):
        last = last[:-1]
    return f'{head} {last}' if head else last


def _extract_kql_rows(json_data: Any) -> list[list[Any]]:
    """
    Extract the row list from a Log Analytics or Application Insights query
    response. Both APIs return a ``tables`` (Application Insights) or
    ``Tables`` (Log Analytics) array; the first table's ``rows``/``Rows``
    contains the result set. Returns an empty list when the response is
    missing or empty.
    """

    if not isinstance(json_data, dict):
        return []
    tables = json_data.get('tables') or json_data.get('Tables') or []
    if not tables:
        return []
    first = tables[0] or {}
    return first.get('rows') or first.get('Rows') or []


# ------------------------------
#    PUBLIC METHODS
# ------------------------------


def _prompt_for_high_cost_sku_acknowledgement(apim_sku: APIM_SKU) -> bool:
    """
    Warn the user about significant costs for Standard and Premium SKUs and require explicit consent.

    Args:
        apim_sku (APIM_SKU): The selected APIM SKU.

    Returns:
        bool: True if the user acknowledges and consents to proceed, False otherwise.
    """

    print_plain()
    print_warning(f'Cost Warning: The {apim_sku.value} SKU incurs significant charges.')
    print_plain('   Standard and Premium tiers are considerably more expensive than Developer or Basic tiers.', blank_above=True)
    print_plain('   Please review the current pricing before proceeding:')
    print_plain('   https://azure.microsoft.com/pricing/details/api-management\n')
    print_plain('ℹ️  Type "yes" to acknowledge the cost and proceed, or press Enter to cancel.')

    while True:
        choice = input('\nAcknowledge cost and proceed? (yes/no): ').strip().lower()

        if choice == 'yes':
            return True

        if choice in ('no', ''):
            return False

        print_plain('❌ Please type "yes" to proceed or "no" (or press Enter) to cancel.')


def _prompt_for_infrastructure_update(rg_name: str) -> tuple[bool, int | None]:
    """
    Prompt the user for infrastructure update confirmation.

    Args:
        rg_name (str): The resource group name.

    Returns:
        tuple: (proceed_with_update, new_index) where:
            - proceed_with_update: True if user wants to proceed with update, False to cancel
            - new_index: None if no index change, integer if user selected option 2
    """
    print_ok(f'Infrastructure already exists: {rg_name}\n')

    print_plain('🔄 Infrastructure Update Options:\n')
    print_plain('   This infrastructure notebook can update the existing infrastructure.')
    print_plain('   Updates are additive and will:')
    print_plain('   • Add new APIs and policy fragments defined in the infrastructure')
    print_plain('   • Update existing infrastructure components to match the template')
    print_plain('   • Preserve manually added samples and configurations\n')

    print_plain('ℹ️ Choose an option (input box at the top of the screen):\n')

    print_plain('     1. Update the existing infrastructure (recommended)')
    print_plain('     2. Use a different index')
    print_plain('     3. Delete the existing resource group first using the clean-up notebook\n')

    print_plain('     Press ESC to cancel\n')

    while True:
        choice = input('\nEnter your choice (1, 2, or 3): ').strip()

        if choice == '1':
            return True, None

        if choice == '2':
            # Option 2: Prompt for a different index
            while True:
                try:
                    new_index_str = input('\nEnter the desired index for the infrastructure: ').strip()
                    if not new_index_str:
                        print_plain('❌ Please enter a valid index number.')
                        continue

                    new_index = int(new_index_str)
                    if new_index <= 0:
                        print_plain('❌ Index must be a positive integer.')
                        continue

                    return False, new_index
                except ValueError:
                    print_plain('❌ Please enter a valid integer for the index.')
        elif choice == '3':
            return False, None
        elif not choice:  # pragma: no cover
            # Empty input (ESC pressed in Jupyter) - cancel
            raise EOFError()

        print_plain('❌ Invalid choice. Please enter 1, 2, or 3.')


def does_infrastructure_exist(infrastructure: INFRASTRUCTURE, index: int, allow_update_option: bool = False) -> bool:
    """
    Check if a specific infrastructure exists by querying the resource group.

    Args:
        infrastructure (INFRASTRUCTURE): The infrastructure type to check.
        index (int): index for multi-instance infrastructures.
        allow_update_option (bool): If True, provides option to proceed with infrastructure update when infrastructure exists.

    Returns:
        bool: True if the infrastructure exists and no update is desired, False if infrastructure doesn't exist or update is confirmed.
    """

    print_plain('🔍 Checking if infrastructure already exists...')

    rg_name = az.get_infra_rg_name(infrastructure, index)

    if az.does_resource_group_exist(rg_name):
        print_ok(f'Infrastructure already exists: {rg_name}')

        if allow_update_option:
            print_plain('🔄 Infrastructure Update Options:\n', blank_above=True)
            print_plain('   This infrastructure notebook can update the existing infrastructure. Updates are additive and will:\n')
            print_plain('   • Add new APIs and policy fragments defined in the infrastructure')
            print_plain('   • Update existing infrastructure components to match the template')
            print_plain('   • Preserve manually added samples and configurations\n')

            print_info('Choose an option (input box at the top of the screen):')
            print_plain('     1. Update the existing infrastructure (recommended and not destructive if samples already exist)')
            print_plain('     2. Use a different index')
            print_plain('     3. Exit, then delete the existing resource group separately via the clean-up notebook')
            print_plain('     (Press ESC to cancel)\n')

            while True:
                choice = input('\nEnter your choice (1, 2, or 3): ').strip()

                if choice == '1':
                    return False  # Allow deployment to proceed
                if choice in ('2', '3'):
                    return True  # Block deployment
                if not choice:  # pragma: no cover
                    # Empty input (ESC pressed in Jupyter) - cancel
                    raise EOFError()

                print_plain('❌ Invalid choice. Please enter 1, 2, or 3.')
        else:
            print_plain('ℹ️  To redeploy, either:')
            print_plain('     1. Use a different index, or')
            print_plain('     2. Exit, then delete the existing resource group separately via the clean-up notebook\n')

        return True

    print_plain('   Infrastructure does not yet exist.')
    return False


# Validation functions will raise ValueError if the value is not valid


def validate_http_verb(val):
    """Validate HTTP verb value."""
    return HTTP_VERB(val)


def validate_sku(val):
    """Validate APIM SKU value."""
    return APIM_SKU(val)


def validate_infrastructure(infra: INFRASTRUCTURE, supported_infras: list[INFRASTRUCTURE]) -> None:
    """
    Validate that the provided infrastructure is supported.

    Args:
        infra (INFRASTRUCTURE): The infrastructure deployment enum value.
        supported_infras (list[INFRASTRUCTURE]): List of supported infrastructure types.

    Raises:
        ValueError: If the infrastructure is not supported.
    """

    if infra not in supported_infras:
        supported_names = ', '.join([i.value for i in supported_infras])
        raise ValueError(f'Unsupported infrastructure: {infra}. Supported infrastructures are: {supported_names}')


def generate_signing_key() -> tuple[str, str]:
    """
    Generate a random signing key string of length 32–100 using [A-Za-z0-9], and return:

    1. The generated ASCII string.
    2. The base64-encoded string of the ASCII bytes.

    Returns:
        tuple[str, str]:
            - random_string (str): The generated random ASCII string.
            - b64 (str): The base64-encoded string of the ASCII bytes.
    """

    # 1) Generate a random length string based on [A-Za-z0-9]
    length = secrets.choice(range(32, 101))
    alphabet = string.ascii_letters + string.digits
    random_string = ''.join(secrets.choice(alphabet) for _ in range(length))

    # 2) Convert the string to an ASCII byte array
    string_in_bytes = random_string.encode('ascii')

    # 3) Base64-encode the ASCII byte array
    b64 = base64.b64encode(string_in_bytes).decode('utf-8')

    return random_string, b64


def wait_for_apim_blob_permissions(apim_name: str, storage_account_name: str, resource_group_name: str, max_wait_minutes: int = 15) -> bool:
    """
    Wait for APIM's managed identity to have Storage Blob Data Reader permissions on the storage account.
    This is a user-friendly wrapper that provides clear feedback during the wait process.

    Args:
        apim_name (str): The name of the API Management service.
        storage_account_name (str): The name of the storage account.
        resource_group_name (str): The name of the resource group.
        max_wait_minutes (int, optional): Maximum time to wait for permissions. Defaults to 15.

    Returns:
        bool: True if permissions are available, False if timeout or error occurred.
    """

    print_info('Azure role assignments can take several minutes to propagate across Azure AD. This check will verify that APIM can access the blob storage before proceeding with tests.\n')

    success = az.check_apim_blob_permissions(apim_name, storage_account_name, resource_group_name, max_wait_minutes)

    if success:
        print_ok('Permission check passed! Ready to proceed with secure blob access tests.')
    else:
        print_error('Permission check failed. Please check the deployment and try again later.')
        print_info('Tip: You can also run the verify-permissions.ps1 script to manually check role assignments.')

    print_plain('')

    return success


def get_endpoint(deployment: INFRASTRUCTURE, rg_name: str, apim_gateway_url: str) -> Tuple[str, dict[str, str] | None, bool]:
    """Determine the endpoint URL, optional request headers, and TLS verification flag for test execution.

    Returns:
        Tuple[str, dict[str, str] | None, bool]: (endpoint_url, request_headers, allow_insecure_tls).
            allow_insecure_tls is True only when routing through Application Gateway, which uses a
            self-signed certificate that we create in the infrastructure deployment.
    """
    # Determine endpoints, URLs, etc. prior to test execution
    endpoints = az.get_endpoints(deployment, rg_name)
    endpoint_url = None
    request_headers = None
    allow_insecure_tls = False

    if endpoints.appgw_hostname and endpoints.appgw_public_ip:
        endpoint_url = f'https://{endpoints.appgw_public_ip}'
        request_headers: dict[str, str] = {'Host': endpoints.appgw_hostname}
        # Application Gateway infrastructures use a self-signed certificate that we create
        # during deployment, so TLS verification must be disabled for requests to succeed.
        allow_insecure_tls = True
    else:
        # Reuse the already-fetched Front Door URL, falling back to the APIM gateway URL.
        endpoint_url = endpoints.afd_endpoint_url or apim_gateway_url

    return endpoint_url, request_headers, allow_insecure_tls


def get_json(json_str: str) -> Any:
    """
    Safely parse a JSON string or file content into a Python object.

    Args:
        json_str (str): The JSON string or file content to parse.

    Returns:
        Any: The parsed JSON object, or None if parsing fails.
    """

    # If the result is a string, try to parse it as JSON
    if isinstance(json_str, str):
        # First try JSON parsing (handles double quotes)
        try:
            return json.loads(json_str)
        except json.JSONDecodeError:
            pass

        # If JSON fails, try Python literal evaluation (handles single quotes)
        try:
            return ast.literal_eval(json_str)
        except (ValueError, SyntaxError) as e:
            print_error(f'Failed to parse deployment output as Python literal. Error: {e}')

    # Return the original result if it's not a string or can't be parsed
    return json_str
