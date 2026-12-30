# Standard Libraries
import ast
import re
from pathlib import Path

# Django Imports
from django.test import SimpleTestCase

# 3rd Party Libraries
import yaml

# Ghostwriter Libraries
from ghostwriter.api.urls import urlpatterns
from ghostwriter.api.views import HasuraActionView, JwtRequiredMixin

REPO_ROOT = Path(__file__).resolve().parents[3]
HASURA_METADATA_DIR = REPO_ROOT / "hasura-docker" / "metadata"
HASURA_TABLE_DIR = HASURA_METADATA_DIR / "databases" / "default" / "tables"

SENSITIVE_TABLES_WITHOUT_SERVICE_SELECT = {
    "auth_group",
    "auth_group_permissions",
    "auth_permission",
    "django_content_type",
    "django_q_task",
    "home_userprofile",
    "rolodex_clientinvite",
    "rolodex_projectinvite",
    "taggit_tag",
    "taggit_taggeditem",
    "users_user_groups",
    "users_user_user_permissions",
}

READ_OPLOG_ID_HEADER = "X-Hasura-Read-Oplog-Id"
READ_PROJECT_IDS_HEADER = "X-Hasura-Read-Project-Ids"
CREATE_OPLOGENTRY_OPLOG_ID_HEADER = "X-Hasura-Create-OplogEntry-Oplog-Id"
UPDATE_OPLOGENTRY_OPLOG_ID_HEADER = "X-Hasura-Update-OplogEntry-Oplog-Id"
DELETE_OPLOGENTRY_OPLOG_ID_HEADER = "X-Hasura-Delete-OplogEntry-Oplog-Id"
SERVICE_TOKEN_ID_HEADER = "X-Hasura-Service-Token-Id"
USER_ID_HEADER = "X-Hasura-User-Id"
COLLAB_REPORT_ID_HEADER = "X-Hasura-Collab-Report-Id"
COLLAB_FINDING_ID_HEADER = "X-Hasura-Collab-Finding-Id"

DISALLOWED_SERVICE_HEADERS = {
    "X-Hasura-User-Id",
    "X-Hasura-Allowed-Oplog-Id",
    "X-Hasura-Allowed-Project-Id",
    "X-Hasura-Read-Project-Id",
    READ_PROJECT_IDS_HEADER,
    "X-Hasura-Create-Oplog-Id",
}

EXPECTED_SERVICE_ACTIONS = {
    "domainByName",
    "downloadEvidence",
    "downloadOplogRecording",
    "finding_by_tag",
    "generateReport",
    "getExtraFieldSpec",
    "observation_by_tag",
    "oplogEntry_by_tag",
    "project_by_tag",
    "report_by_tag",
    "reportedFinding_by_tag",
    "reportedObservation_by_tag",
    "setTags",
    "tags",
}


def project_scope_filter(*path):
    """
    Return a service-token project-read filter for an existing path to Project.

    Existing expectations use ``project_id`` when the table had a direct project
    FK and ``id`` when the path already ended at Project. Normalize both cases
    to the Project relationship so service tokens can use the DB-backed access
    view instead of a project-ID session-variable array.
    """
    normalized_path = list(path)
    if normalized_path and normalized_path[-1] == "project_id":
        normalized_path[-1] = "project"
    elif normalized_path and normalized_path[-1] == "id":
        normalized_path.pop()
    return service_token_project_access_filter(*normalized_path)


def service_token_project_access_filter(*path):
    expression = {
        "serviceTokenProjectAccesses": {"token_id": {"_eq": SERVICE_TOKEN_ID_HEADER}}
    }
    for segment in reversed(path):
        expression = {segment: expression}
    return expression


def user_project_access_filter(*path):
    expression = {
        "_or": [
            {"invites": {"user_id": {"_eq": USER_ID_HEADER}}},
            {"assignments": {"operator_id": {"_eq": USER_ID_HEADER}}},
            {"client": {"invites": {"user_id": {"_eq": USER_ID_HEADER}}}},
        ]
    }
    for segment in reversed(path):
        expression = {segment: expression}
    return expression


def evidence_project_filter():
    return project_scope_filter("report", "project_id")


def report_template_project_filter():
    return {
        "_or": [
            {"client_id": {"_is_null": True}},
            project_scope_filter("client", "projects", "id"),
        ]
    }


def service_token_domain_access_filter(*path):
    expression = {
        "serviceTokenDomainAccesses": {"token_id": {"_eq": SERVICE_TOKEN_ID_HEADER}}
    }
    for segment in reversed(path):
        expression = {segment: expression}
    return expression


def service_token_static_server_access_filter(*path):
    expression = {
        "serviceTokenStaticServerAccesses": {
            "token_id": {"_eq": SERVICE_TOKEN_ID_HEADER}
        }
    }
    for segment in reversed(path):
        expression = {segment: expression}
    return expression


def users_project_filter():
    return {
        "_and": [
            {"is_active": {"_eq": True}},
            {
                "serviceTokenUserAccesses": {
                    "token_id": {"_eq": SERVICE_TOKEN_ID_HEADER}
                }
            },
        ]
    }


def user_feature_flag_check(flag_name):
    return {
        "_exists": {
            "_table": {"name": "users_user", "schema": "public"},
            "_where": {
                "_and": [
                    {"id": {"_eq": "X-Hasura-User-Id"}},
                    {flag_name: {"_eq": True}},
                ]
            },
        }
    }


def privileged_user_filter():
    return {
        "_exists": {
            "_table": {"name": "users_user", "schema": "public"},
            "_where": {
                "_and": [
                    {"id": {"_eq": USER_ID_HEADER}},
                    {"is_active": {"_eq": True}},
                    {
                        "_or": [
                            {"role": {"_in": ["admin", "manager"]}},
                            {"is_staff": {"_eq": True}},
                        ]
                    },
                ]
            },
        }
    }


def collab_evidence_filter():
    return {
        "_and": [
            {
                "_or": [
                    privileged_user_filter(),
                    user_project_access_filter("report", "project"),
                ]
            },
            {"report_id": {"_eq": COLLAB_REPORT_ID_HEADER}},
        ]
    }


EXPECTED_COLLAB_SELECT_PERMISSIONS = {
    "reporting_evidence": {
        "columns": [
            "caption",
            "description",
            "document",
            "friendly_name",
            "id",
            "report_id",
        ],
        "filter": collab_evidence_filter(),
    },
    "reporting_findingtype": {
        "columns": ["finding_type", "id"],
        "filter": {},
    },
    "reporting_severity": {
        "columns": ["id", "severity"],
        "filter": {},
    },
}

EXPECTED_SERVICE_SELECT_FILTERS = {
    "api_service_token_domain_access": {"token_id": {"_eq": SERVICE_TOKEN_ID_HEADER}},
    "api_service_token_project_access": {"token_id": {"_eq": SERVICE_TOKEN_ID_HEADER}},
    "api_service_token_static_server_access": {
        "token_id": {"_eq": SERVICE_TOKEN_ID_HEADER}
    },
    "api_service_token_user_access": {"token_id": {"_eq": SERVICE_TOKEN_ID_HEADER}},
    "oplog_oplog": {
        "_or": [
            {"id": {"_eq": READ_OPLOG_ID_HEADER}},
            service_token_project_access_filter("project"),
        ]
    },
    "oplog_oplogentry": {
        "_or": [
            {"oplog_id_id": {"_eq": READ_OPLOG_ID_HEADER}},
            service_token_project_access_filter("log", "project"),
        ]
    },
    "oplog_oplogentryevidence": {
        "_and": [
            {"evidence": evidence_project_filter()},
            {"oplogEntry": project_scope_filter("log", "project_id")},
        ]
    },
    "oplog_oplogentryrecording": {
        "_or": [
            {"oplogEntry": {"oplog_id_id": {"_eq": READ_OPLOG_ID_HEADER}}},
            {"oplogEntry": project_scope_filter("log", "project_id")},
        ]
    },
    "oplog_oplogsanitization": {
        "_or": [
            {"oplog_id": {"_eq": READ_OPLOG_ID_HEADER}},
            service_token_project_access_filter("oplog", "project"),
        ]
    },
    "reporting_archive": project_scope_filter("project_id"),
    "reporting_doctype": {},
    "reporting_evidence": service_token_project_access_filter("report", "project"),
    "reporting_finding": {},
    "reporting_findingnote": {},
    "reporting_findingtype": {},
    "reporting_localfindingnote": project_scope_filter(
        "finding", "report", "project_id"
    ),
    "reporting_observation": {},
    "reporting_report": service_token_project_access_filter("project"),
    "reporting_reportfindinglink": project_scope_filter("report", "project_id"),
    "reporting_reportobservationlink": project_scope_filter("report", "project_id"),
    "reporting_reporttemplate": report_template_project_filter(),
    "reporting_severity": {},
    "rolodex_client": project_scope_filter("projects", "id"),
    "rolodex_clientcontact": project_scope_filter("client", "projects", "id"),
    "rolodex_clientnote": project_scope_filter("client", "projects", "id"),
    "rolodex_deconfliction": project_scope_filter("project_id"),
    "rolodex_deconflictionstatus": {},
    "rolodex_objectivepriority": {},
    "rolodex_objectivestatus": {},
    "rolodex_project": service_token_project_access_filter(),
    "rolodex_projectassignment": project_scope_filter("project_id"),
    "rolodex_projectcontact": project_scope_filter("project_id"),
    "rolodex_projectnote": project_scope_filter("project_id"),
    "rolodex_projectobjective": project_scope_filter("project_id"),
    "rolodex_projectrole": {},
    "rolodex_projectscope": project_scope_filter("project_id"),
    "rolodex_projectsubtask": project_scope_filter("objective", "project_id"),
    "rolodex_projecttarget": project_scope_filter("project_id"),
    "rolodex_projecttype": {},
    "rolodex_whitecard": project_scope_filter("project_id"),
    "shepherd_activitytype": {},
    "shepherd_auxserveraddress": service_token_static_server_access_filter("server"),
    "shepherd_domain": service_token_domain_access_filter(),
    "shepherd_domainnote": service_token_domain_access_filter("domain"),
    "shepherd_domainserverconnection": project_scope_filter("project_id"),
    "shepherd_domainstatus": {},
    "shepherd_healthstatus": {},
    "shepherd_history": project_scope_filter("project_id"),
    "shepherd_serverhistory": project_scope_filter("project_id"),
    "shepherd_servernote": service_token_static_server_access_filter("staticServer"),
    "shepherd_serverprovider": {},
    "shepherd_serverrole": {},
    "shepherd_serverstatus": {},
    "shepherd_staticserver": service_token_static_server_access_filter(),
    "shepherd_transientserver": project_scope_filter("project_id"),
    "shepherd_whoisstatus": {},
    "users_user": users_project_filter(),
}

EXPECTED_SERVICE_SELECT_TABLES = set(EXPECTED_SERVICE_SELECT_FILTERS)

SERVICE_FORBIDDEN_SELECT_TABLES = {
    "commandcenter_companyinformation",
    "commandcenter_extrafieldmodel",
    "commandcenter_extrafieldspec",
    "commandcenter_reportconfiguration",
}


def load_yaml(path):
    with path.open() as handle:
        return yaml.safe_load(handle)


def action_arguments(action_name):
    actions_graphql = (HASURA_METADATA_DIR / "actions.graphql").read_text()
    match = re.search(
        rf"\b{re.escape(action_name)}\s*\((?P<args>.*?)\)\s*:",
        actions_graphql,
        flags=re.DOTALL,
    )
    if not match:
        return {}

    arguments = {}
    for line in match.group("args").splitlines():
        line = line.strip()
        if not line:
            continue
        name, type_name = line.split(":", 1)
        arguments[name.strip()] = type_name.strip()
    return arguments


def table_metadata():
    for path in sorted(HASURA_TABLE_DIR.glob("public_*.yaml")):
        data = load_yaml(path)
        yield path, data


def get_service_select_permission(table):
    return next(
        (
            permission
            for permission in table.get("select_permissions", [])
            if permission.get("role") == "service"
        ),
        None,
    )


def get_service_permission(table, permission_type):
    return next(
        (
            permission
            for permission in table.get(permission_type, [])
            if permission.get("role") == "service"
        ),
        None,
    )


def get_role_permission(table, role, permission_type):
    return next(
        (
            permission
            for permission in table.get(permission_type, [])
            if permission.get("role") == role
        ),
        None,
    )


def iter_scalar_values(value):
    if isinstance(value, dict):
        for nested_value in value.values():
            yield from iter_scalar_values(nested_value)
    elif isinstance(value, list):
        for nested_value in value:
            yield from iter_scalar_values(nested_value)
    else:
        yield value


def action_path(action):
    handler = action["definition"]["handler"]
    return handler.split("}}/", 1)[1]


def view_class_for_action_path(path):
    for urlpattern in urlpatterns:
        if urlpattern.pattern.match(path):
            callback = urlpattern.callback
            return getattr(callback, "view_class", None)
    return None


class HasuraMetadataActionSchemaTests(SimpleTestCase):
    """Validate Hasura action schemas match Django action contracts."""

    def test_upload_evidence_requires_report_and_removes_finding_arguments(self):
        arguments = action_arguments("uploadEvidence")

        self.assertEqual(arguments["report"], "Int!")
        self.assertNotIn("finding", arguments)
        self.assertNotIn("findingId", arguments)

    def test_generate_oplog_token_accepts_an_optional_expiry_date(self):
        arguments = action_arguments("generateOplogToken")

        self.assertEqual(arguments["expiryDate"], "date")

    def test_tag_actions_require_bearer_authentication(self):
        actions_metadata = load_yaml(HASURA_METADATA_DIR / "actions.yaml")
        tag_action_views = {
            action["name"]: view_class_for_action_path(action_path(action))
            for action in actions_metadata["actions"]
            if action_path(action).startswith("tags/")
        }

        self.assertTrue(tag_action_views)
        for action_name, view_class in tag_action_views.items():
            self.assertIsNotNone(view_class, action_name)
            self.assertTrue(
                issubclass(view_class, JwtRequiredMixin),
                action_name,
            )

    def test_hasura_action_secret_has_no_default(self):
        settings_path = REPO_ROOT / "config" / "settings" / "base.py"
        settings_tree = ast.parse(settings_path.read_text())
        assignment = next(
            node
            for node in settings_tree.body
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "HASURA_ACTION_SECRET"
                for target in node.targets
            )
        )

        self.assertIsInstance(assignment.value, ast.Call)
        self.assertEqual(assignment.value.args[0].value, "HASURA_ACTION_SECRET")
        self.assertNotIn(
            "default", {keyword.arg for keyword in assignment.value.keywords}
        )

    def test_nginx_blocks_direct_access_to_tag_action_handlers(self):
        config_path = (
            REPO_ROOT / "compose" / "production" / "nginx" / "nginx_common.conf"
        )
        config = config_path.read_text()
        location = re.search(
            r"location ~ (?P<pattern>\^/api/tags/\S+) \{\s*return 404;\s*\}",
            config,
        )

        self.assertIsNotNone(location)
        pattern = re.compile(location.group("pattern"))
        for action_path_value in (
            "/api/tags/get",
            "/api/tags/set",
            "/api/tags/get_by/report_finding_link",
        ):
            self.assertIsNotNone(pattern.fullmatch(action_path_value))
        self.assertIsNone(pattern.fullmatch("/api/token/create"))


class HasuraMetadataServiceRoleTests(SimpleTestCase):
    """Validate service-token Hasura metadata stays explicitly scoped."""

    def test_service_select_tables_match_project_read_contract(self):
        service_select_tables = {
            table["table"]["name"]
            for _, table in table_metadata()
            if get_service_select_permission(table)
        }

        self.assertSetEqual(service_select_tables, EXPECTED_SERVICE_SELECT_TABLES)

    def test_sensitive_tables_do_not_grant_service_select(self):
        service_select_tables = {
            table["table"]["name"]
            for _, table in table_metadata()
            if get_service_select_permission(table)
        }

        self.assertFalse(
            SENSITIVE_TABLES_WITHOUT_SERVICE_SELECT & service_select_tables,
            "Sensitive tables unexpectedly grant service select permissions",
        )

    def test_commandcenter_configuration_tables_do_not_grant_service_select(self):
        service_select_tables = {
            table["table"]["name"]
            for _, table in table_metadata()
            if get_service_select_permission(table)
        }

        self.assertFalse(
            SERVICE_FORBIDDEN_SELECT_TABLES & service_select_tables,
            "Command center configuration tables unexpectedly grant service select permissions",
        )

    def test_service_select_permissions_match_expected_scope_filters(self):
        mismatched_tables = {}
        for _, table in table_metadata():
            table_name = table["table"]["name"]
            service_select_permission = get_service_select_permission(table)
            if not service_select_permission:
                continue

            expected_filter = EXPECTED_SERVICE_SELECT_FILTERS[table_name]
            actual_filter = service_select_permission["permission"].get("filter")
            if actual_filter != expected_filter:
                mismatched_tables[table_name] = {
                    "expected": expected_filter,
                    "actual": actual_filter,
                }

        self.assertEqual(mismatched_tables, {})

    def test_project_metadata_has_service_token_project_access_relationship(self):
        project_metadata = load_yaml(HASURA_TABLE_DIR / "public_rolodex_project.yaml")
        service_token_relationships = [
            relationship
            for relationship in project_metadata.get("array_relationships", [])
            if relationship.get("name") == "serviceTokenProjectAccesses"
        ]

        self.assertEqual(
            service_token_relationships,
            [
                {
                    "name": "serviceTokenProjectAccesses",
                    "using": {
                        "manual_configuration": {
                            "column_mapping": {"id": "project_id"},
                            "insertion_order": None,
                            "remote_table": {
                                "name": "api_service_token_project_access",
                                "schema": "public",
                            },
                        }
                    },
                }
            ],
        )

    def test_user_metadata_has_service_token_user_access_relationship(self):
        user_metadata = load_yaml(HASURA_TABLE_DIR / "public_users_user.yaml")
        service_token_relationships = [
            relationship
            for relationship in user_metadata.get("array_relationships", [])
            if relationship.get("name") == "serviceTokenUserAccesses"
        ]

        self.assertEqual(
            service_token_relationships,
            [
                {
                    "name": "serviceTokenUserAccesses",
                    "using": {
                        "manual_configuration": {
                            "column_mapping": {"id": "user_id"},
                            "insertion_order": None,
                            "remote_table": {
                                "name": "api_service_token_user_access",
                                "schema": "public",
                            },
                        }
                    },
                }
            ],
        )

    def test_domain_metadata_has_service_token_domain_access_relationship(self):
        domain_metadata = load_yaml(HASURA_TABLE_DIR / "public_shepherd_domain.yaml")
        service_token_relationships = [
            relationship
            for relationship in domain_metadata.get("array_relationships", [])
            if relationship.get("name") == "serviceTokenDomainAccesses"
        ]

        self.assertEqual(
            service_token_relationships,
            [
                {
                    "name": "serviceTokenDomainAccesses",
                    "using": {
                        "manual_configuration": {
                            "column_mapping": {"id": "domain_id"},
                            "insertion_order": None,
                            "remote_table": {
                                "name": "api_service_token_domain_access",
                                "schema": "public",
                            },
                        }
                    },
                }
            ],
        )

    def test_static_server_metadata_has_service_token_static_server_access_relationship(
        self,
    ):
        static_server_metadata = load_yaml(
            HASURA_TABLE_DIR / "public_shepherd_staticserver.yaml"
        )
        service_token_relationships = [
            relationship
            for relationship in static_server_metadata.get("array_relationships", [])
            if relationship.get("name") == "serviceTokenStaticServerAccesses"
        ]

        self.assertEqual(
            service_token_relationships,
            [
                {
                    "name": "serviceTokenStaticServerAccesses",
                    "using": {
                        "manual_configuration": {
                            "column_mapping": {"id": "server_id"},
                            "insertion_order": None,
                            "remote_table": {
                                "name": "api_service_token_static_server_access",
                                "schema": "public",
                            },
                        }
                    },
                }
            ],
        )

    def test_service_permissions_do_not_use_user_or_legacy_scope_headers(self):
        unexpected_header_uses = []
        for _, table in table_metadata():
            table_name = table["table"]["name"]
            for permission_type in (
                "select_permissions",
                "insert_permissions",
                "update_permissions",
                "delete_permissions",
            ):
                for permission in table.get(permission_type, []):
                    if permission.get("role") != "service":
                        continue
                    values = set(iter_scalar_values(permission.get("permission", {})))
                    unexpected_headers = values & DISALLOWED_SERVICE_HEADERS
                    if unexpected_headers:
                        unexpected_header_uses.append(
                            (table_name, permission_type, sorted(unexpected_headers))
                        )

        self.assertEqual(unexpected_header_uses, [])

    def test_service_mutations_are_limited_to_oplog_entries(self):
        service_mutations = set()
        for _, table in table_metadata():
            table_name = table["table"]["name"]
            for permission_type in (
                "insert_permissions",
                "update_permissions",
                "delete_permissions",
            ):
                if get_service_permission(table, permission_type):
                    service_mutations.add((table_name, permission_type))

        self.assertSetEqual(
            service_mutations,
            {
                ("oplog_oplogentry", "insert_permissions"),
                ("oplog_oplogentry", "update_permissions"),
                ("oplog_oplogentry", "delete_permissions"),
            },
        )

    def test_service_oplog_entry_mutations_use_action_specific_headers(self):
        table = load_yaml(HASURA_TABLE_DIR / "public_oplog_oplogentry.yaml")

        insert_permission = get_service_permission(table, "insert_permissions")[
            "permission"
        ]
        self.assertEqual(
            insert_permission["check"],
            {"oplog_id_id": {"_eq": CREATE_OPLOGENTRY_OPLOG_ID_HEADER}},
        )

        update_permission = get_service_permission(table, "update_permissions")[
            "permission"
        ]
        self.assertEqual(
            update_permission["filter"],
            {"oplog_id_id": {"_eq": UPDATE_OPLOGENTRY_OPLOG_ID_HEADER}},
        )
        self.assertEqual(
            update_permission["check"],
            {"oplog_id_id": {"_eq": UPDATE_OPLOGENTRY_OPLOG_ID_HEADER}},
        )

        delete_permission = get_service_permission(table, "delete_permissions")[
            "permission"
        ]
        self.assertEqual(
            delete_permission["filter"],
            {"oplog_id_id": {"_eq": DELETE_OPLOGENTRY_OPLOG_ID_HEADER}},
        )

    def test_service_checkouts_remain_project_scoped(self):
        expected_checkout_filters = {
            "public_shepherd_history.yaml": project_scope_filter("project_id"),
            "public_shepherd_serverhistory.yaml": project_scope_filter("project_id"),
            "public_shepherd_domainserverconnection.yaml": project_scope_filter(
                "project_id"
            ),
        }

        for filename, expected_filter in expected_checkout_filters.items():
            table = load_yaml(HASURA_TABLE_DIR / filename)
            service_select_permission = get_service_select_permission(table)

            self.assertEqual(
                service_select_permission["permission"].get("filter"),
                expected_filter,
                filename,
            )

    def test_user_role_cannot_query_background_tasks(self):
        table = load_yaml(HASURA_TABLE_DIR / "public_django_q_task.yaml")

        self.assertIsNone(get_role_permission(table, "user", "select_permissions"))

    def test_recording_text_select_access_is_explicit(self):
        table = load_yaml(HASURA_TABLE_DIR / "public_oplog_oplogentryrecording.yaml")
        expected_columns = [
            "id",
            "oplog_entry_id",
            "recording_file",
            "recording_text",
            "uploaded_by_id",
            "uploaded_date",
        ]

        for role in ("manager", "user", "service"):
            permission = get_role_permission(table, role, "select_permissions")
            self.assertEqual(
                permission["permission"].get("columns"),
                expected_columns,
                role,
            )

    def test_service_actions_require_explicit_django_authorization(self):
        actions_metadata = load_yaml(HASURA_METADATA_DIR / "actions.yaml")
        service_actions = [
            action
            for action in actions_metadata["actions"]
            if any(
                permission.get("role") == "service"
                for permission in action.get("permissions", [])
            )
        ]
        actions_missing_authorization = []

        for action in service_actions:
            view_class = view_class_for_action_path(action_path(action))
            if view_class is None or not issubclass(view_class, HasuraActionView):
                actions_missing_authorization.append(action["name"])
                continue

            has_static_requirements = bool(
                getattr(view_class, "service_token_permission_requirements", ())
            )
            overrides_requirements = (
                view_class.get_service_token_permission_requirements
                is not HasuraActionView.get_service_token_permission_requirements
            )
            if not has_static_requirements and not overrides_requirements:
                actions_missing_authorization.append(action["name"])

        # domainByName delegates row authorization to Hasura using the caller's token.
        self.assertCountEqual(actions_missing_authorization, ["whoami", "domainByName"])

    def test_service_action_metadata_matches_project_read_contract(self):
        actions_metadata = load_yaml(HASURA_METADATA_DIR / "actions.yaml")
        service_actions = {
            action["name"]
            for action in actions_metadata["actions"]
            if action["name"] != "whoami"
            and any(
                permission.get("role") == "service"
                for permission in action.get("permissions", [])
            )
        }

        self.assertSetEqual(service_actions, EXPECTED_SERVICE_ACTIONS)


class HasuraMetadataCollabRoleTests(SimpleTestCase):
    """Validate collaborative editor JWTs have only the required Hasura access."""

    def test_collab_select_tables_match_editor_contract(self):
        collab_select_tables = {
            table["table"]["name"]
            for _, table in table_metadata()
            if get_role_permission(table, "collab", "select_permissions")
        }

        self.assertSetEqual(
            collab_select_tables,
            set(EXPECTED_COLLAB_SELECT_PERMISSIONS),
        )

    def test_collab_select_permissions_match_expected_filters(self):
        mismatched_tables = {}
        for _, table in table_metadata():
            table_name = table["table"]["name"]
            collab_select_permission = get_role_permission(
                table,
                "collab",
                "select_permissions",
            )
            if not collab_select_permission:
                continue

            expected_permission = EXPECTED_COLLAB_SELECT_PERMISSIONS[table_name]
            actual_permission = collab_select_permission["permission"]
            if (
                actual_permission.get("columns") != expected_permission["columns"]
                or actual_permission.get("filter") != expected_permission["filter"]
            ):
                mismatched_tables[table_name] = {
                    "expected": expected_permission,
                    "actual": actual_permission,
                }

        self.assertEqual(mismatched_tables, {})

    def test_collab_role_has_no_actions_or_mutations(self):
        actions_metadata = load_yaml(HASURA_METADATA_DIR / "actions.yaml")
        collab_actions = [
            action["name"]
            for action in actions_metadata["actions"]
            if any(
                permission.get("role") == "collab"
                for permission in action.get("permissions", [])
            )
        ]
        collab_mutations = []
        for _, table in table_metadata():
            table_name = table["table"]["name"]
            for permission_type in (
                "insert_permissions",
                "update_permissions",
                "delete_permissions",
            ):
                if get_role_permission(table, "collab", permission_type):
                    collab_mutations.append((table_name, permission_type))

        self.assertEqual(collab_actions, [])
        self.assertEqual(collab_mutations, [])


class HasuraMetadataUserRoleTests(SimpleTestCase):
    """Validate user-role Hasura metadata for app-level RBAC contracts."""

    def test_oplog_entry_parent_is_set_only_at_creation(self):
        table = load_yaml(HASURA_TABLE_DIR / "public_oplog_oplogentry.yaml")
        for role in ("user", "manager", "service"):
            with self.subTest(role=role):
                insert = get_role_permission(table, role, "insert_permissions")["permission"]
                update = get_role_permission(table, role, "update_permissions")["permission"]
                self.assertIn("oplog_id_id", insert["columns"])
                self.assertNotIn("oplog_id_id", update["columns"])
                self.assertIn("command", update["columns"])

    def test_server_checkout_requires_action_for_creation(self):
        table = load_yaml(HASURA_TABLE_DIR / "public_shepherd_serverhistory.yaml")
        for role in ("user", "manager"):
            with self.subTest(role=role):
                self.assertIsNone(get_role_permission(table, role, "insert_permissions"))

    def test_manager_can_edit_checkouts_by_any_operator(self):
        for name in ("history", "serverhistory"):
            with self.subTest(table=name):
                table = load_yaml(HASURA_TABLE_DIR / f"public_shepherd_{name}.yaml")
                update = get_role_permission(table, "manager", "update_permissions")["permission"]
                self.assertEqual(update["filter"], {})
                self.assertNotIn("operator_id", update["columns"])

    def test_checkout_updates_preserve_project_and_client(self):
        for name in ("history", "serverhistory"):
            table = load_yaml(HASURA_TABLE_DIR / f"public_shepherd_{name}.yaml")
            for role in ("user", "manager"):
                with self.subTest(table=name, role=role):
                    update = get_role_permission(table, role, "update_permissions")["permission"]
                    self.assertNotIn("project_id", update["columns"])
                    self.assertNotIn("client_id", update["columns"])

    def test_server_checkout_updates_preserve_server(self):
        table = load_yaml(HASURA_TABLE_DIR / "public_shepherd_serverhistory.yaml")
        for role in ("user", "manager"):
            with self.subTest(role=role):
                update = get_role_permission(table, role, "update_permissions")["permission"]
                self.assertNotIn("server_id", update["columns"])

    def test_evidence_mutations_cannot_write_or_reassign_uploads(self):
        table = load_yaml(HASURA_TABLE_DIR / "public_reporting_evidence.yaml")
        self.assertFalse(table.get("insert_permissions"))
        for role in ("user", "manager"):
            with self.subTest(role=role):
                update = get_role_permission(table, role, "update_permissions")["permission"]
                self.assertNotIn("document", update["columns"])
                self.assertNotIn("report_id", update["columns"])

    def test_project_contact_reassignment_requires_destination_access(self):
        table = load_yaml(HASURA_TABLE_DIR / "public_rolodex_projectcontact.yaml")
        insert = get_role_permission(table, "user", "insert_permissions")["permission"]
        update = get_role_permission(table, "user", "update_permissions")["permission"]
        self.assertIn("project_id", update["columns"])
        self.assertCountEqual(
            insert["check"]["project"]["_or"],
            user_project_access_filter("project")["project"]["_or"],
        )
        self.assertEqual(update["check"], insert["check"])
        self.assertEqual(update["filter"], insert["check"])

    def test_local_finding_note_mutations_require_ownership_and_project_access(self):
        table = load_yaml(HASURA_TABLE_DIR / "public_reporting_localfindingnote.yaml")
        update_permission = get_role_permission(table, "user", "update_permissions")[
            "permission"
        ]
        delete_permission = get_role_permission(table, "user", "delete_permissions")[
            "permission"
        ]
        owner_filter = {"operator_id": {"_eq": USER_ID_HEADER}}
        project_access_filter = {
            "_or": [
                {
                    "finding": {
                        "report": {
                            "project": {
                                "_or": [
                                    {
                                        "client": {
                                            "invites": {
                                                "user_id": {"_eq": USER_ID_HEADER}
                                            }
                                        }
                                    },
                                    {"invites": {"user_id": {"_eq": USER_ID_HEADER}}},
                                    {
                                        "assignments": {
                                            "operator_id": {"_eq": USER_ID_HEADER}
                                        }
                                    },
                                ]
                            }
                        }
                    }
                }
            ]
        }
        expected_mutation_filter = {"_and": [owner_filter, project_access_filter]}

        self.assertEqual(update_permission["filter"], expected_mutation_filter)
        self.assertEqual(update_permission["check"], project_access_filter)
        self.assertEqual(delete_permission["filter"], expected_mutation_filter)

    def test_inventory_mutations_validate_user_controlled_names(self):
        domains = load_yaml(HASURA_TABLE_DIR / "public_shepherd_domain.yaml")
        for role in ("manager", "user"):
            self.assertIsNone(get_role_permission(domains, role, "insert_permissions"))
            self.assertIsNone(get_role_permission(domains, role, "update_permissions"))

        expected_checks = {
            "public_shepherd_staticserver.yaml": {
                "name": {
                    "_regex": r"^(?:[A-Za-z0-9](?:[A-Za-z0-9._-]{0,253}[A-Za-z0-9])?)?$"
                }
            },
        }

        for filename, expected_check in expected_checks.items():
            table = load_yaml(HASURA_TABLE_DIR / filename)
            for role in ("manager", "user"):
                for permission_type in ("insert_permissions", "update_permissions"):
                    permission = get_role_permission(table, role, permission_type)
                    self.assertEqual(
                        permission["permission"]["check"],
                        expected_check,
                        f"{filename}: {role} {permission_type}",
                    )

    def test_reporting_library_graphql_names_match_editor_contract(self):
        expected_names = {
            "public_reporting_finding.yaml": "finding",
            "public_reporting_observation.yaml": "observation",
            "public_reporting_reportfindinglink.yaml": "reportedFinding",
            "public_reporting_reportobservationlink.yaml": "reportedObservation",
        }

        for filename, custom_name in expected_names.items():
            table = load_yaml(HASURA_TABLE_DIR / filename)

            self.assertEqual(
                table["configuration"].get("custom_name"),
                custom_name,
                filename,
            )

    def test_library_write_permissions_require_user_feature_flags(self):
        expectations = {
            "public_reporting_finding.yaml": {
                "insert_permissions": ("check", "enable_finding_create"),
                "update_permissions": ("check", "enable_finding_edit"),
                "delete_permissions": ("filter", "enable_finding_delete"),
            },
            "public_reporting_observation.yaml": {
                "insert_permissions": ("check", "enable_observation_create"),
                "update_permissions": ("check", "enable_observation_edit"),
                "delete_permissions": ("filter", "enable_observation_delete"),
            },
        }

        for filename, permission_expectations in expectations.items():
            table = load_yaml(HASURA_TABLE_DIR / filename)
            for permission_type, (
                check_field,
                feature_flag,
            ) in permission_expectations.items():
                permission = get_role_permission(table, "user", permission_type)
                self.assertEqual(
                    permission["permission"].get(check_field),
                    user_feature_flag_check(feature_flag),
                    f"{filename} {permission_type}",
                )

    def test_report_template_assignments_are_not_graphql_writable(self):
        table = load_yaml(HASURA_TABLE_DIR / "public_reporting_report.yaml")
        template_columns = {"docx_template_id", "pptx_template_id"}

        for role in ("manager", "user"):
            for permission_type in ("insert_permissions", "update_permissions"):
                permission = get_role_permission(table, role, permission_type)
                writable_columns = set(permission["permission"].get("columns", []))
                self.assertFalse(
                    template_columns & writable_columns,
                    f"{role} {permission_type}",
                )

    def test_user_template_mutations_require_server_authorization(self):
        table = load_yaml(HASURA_TABLE_DIR / "public_reporting_reporttemplate.yaml")
        actions_metadata = load_yaml(HASURA_METADATA_DIR / "actions.yaml")
        delete_action = next(
            action
            for action in actions_metadata["actions"]
            if action["name"] == "deleteTemplate"
        )

        self.assertIsNone(get_role_permission(table, "user", "delete_permissions"))
        # The user role reaches the Action for per-user capability checks in Django.
        # Hasura's built-in admin role has implicit access to every action.
        self.assertSetEqual(
            {permission["role"] for permission in delete_action.get("permissions", [])},
            {"manager", "user"},
        )
        for permission_type in ("insert_permissions", "update_permissions"):
            permission = get_role_permission(table, "user", permission_type)
            if permission:
                self.assertNotIn(
                    "protected",
                    permission["permission"].get("columns", []),
                    permission_type,
                )

    def test_report_project_is_not_graphql_updateable(self):
        table = load_yaml(HASURA_TABLE_DIR / "public_reporting_report.yaml")

        for role in ("manager", "user"):
            permission = get_role_permission(table, role, "update_permissions")
            writable_columns = set(permission["permission"].get("columns", []))
            self.assertNotIn("project_id", writable_columns, role)
