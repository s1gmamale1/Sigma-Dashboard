"""Frozen sqlite_master DDL from W4 commit 5af8858; preserve SQL byte for byte."""

from types import MappingProxyType


W4_SQLITE_SCHEMA = MappingProxyType({
    'delivery_projects': frozenset((
        (
            'index',
            'ix_delivery_projects_status',
            'CREATE INDEX ix_delivery_projects_status ON delivery_projects (status)',
        ),
        (
            'table',
            'delivery_projects',
            ('CREATE TABLE delivery_projects (\n'
             '\tid INTEGER NOT NULL, \n'
             '\tslug VARCHAR(80) NOT NULL, \n'
             '\tname VARCHAR(180) NOT NULL, \n'
             "\tdescription TEXT DEFAULT '' NOT NULL, \n"
             "\tstatus VARCHAR(24) DEFAULT 'active' NOT NULL, \n"
             '\tcreated_by_user_id INTEGER NOT NULL, \n'
             '\tarchived_at DATETIME, \n'
             "\tversion INTEGER DEFAULT '1' NOT NULL, \n"
             "\twrite_seq INTEGER DEFAULT '0' NOT NULL, \n"
             '\tcreated_at DATETIME NOT NULL, \n'
             '\tupdated_at DATETIME NOT NULL, \n'
             '\tPRIMARY KEY (id), \n'
             '\tCONSTRAINT uq_delivery_project_slug UNIQUE (slug), \n'
             "\tCONSTRAINT ck_delivery_project_status CHECK (status in ('active', 'archived')), \n"
             '\tCONSTRAINT ck_delivery_project_version CHECK (version >= 1), \n'
             '\tCONSTRAINT ck_delivery_project_write_seq CHECK (write_seq >= 0), \n'
             "\tCONSTRAINT ck_delivery_project_archived_at CHECK ((status <> 'archived' AND "
             "archived_at IS NULL) OR (status = 'archived' AND archived_at IS NOT NULL)), \n"
             '\tFOREIGN KEY(created_by_user_id) REFERENCES users (id) ON DELETE RESTRICT\n'
             ')'),
        ),
    )),
    'delivery_project_members': frozenset((
        (
            'index',
            'ix_delivery_members_user_project',
            ('CREATE INDEX ix_delivery_members_user_project ON delivery_project_members (user_id, '
             'project_id)'),
        ),
        (
            'table',
            'delivery_project_members',
            ('CREATE TABLE delivery_project_members (\n'
             '\tid INTEGER NOT NULL, \n'
             '\tproject_id INTEGER NOT NULL, \n'
             '\tuser_id INTEGER NOT NULL, \n'
             "\tkind VARCHAR(16) DEFAULT 'member' NOT NULL, \n"
             '\tadded_by_user_id INTEGER, \n'
             "\tversion INTEGER DEFAULT '1' NOT NULL, \n"
             '\tcreated_at DATETIME NOT NULL, \n'
             '\tupdated_at DATETIME NOT NULL, \n'
             '\tPRIMARY KEY (id), \n'
             '\tCONSTRAINT uq_delivery_member_project_user UNIQUE (project_id, user_id), \n'
             "\tCONSTRAINT ck_delivery_member_kind CHECK (kind in ('manager', 'member')), \n"
             '\tCONSTRAINT ck_delivery_member_version CHECK (version >= 1), \n'
             '\tFOREIGN KEY(project_id) REFERENCES delivery_projects (id) ON DELETE CASCADE, \n'
             '\tFOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE, \n'
             '\tFOREIGN KEY(added_by_user_id) REFERENCES users (id) ON DELETE SET NULL\n'
             ')'),
        ),
    )),
    'delivery_milestones': frozenset((
        (
            'index',
            'ix_delivery_milestones_project_order',
            ('CREATE INDEX ix_delivery_milestones_project_order ON delivery_milestones '
             '(project_id, sort_order, id)'),
        ),
        (
            'table',
            'delivery_milestones',
            ('CREATE TABLE delivery_milestones (\n'
             '\tid INTEGER NOT NULL, \n'
             '\tproject_id INTEGER NOT NULL, \n'
             '\ttitle VARCHAR(180) NOT NULL, \n'
             "\tdescription TEXT DEFAULT '' NOT NULL, \n"
             '\tdue_date DATE, \n'
             "\tsort_order INTEGER DEFAULT '0' NOT NULL, \n"
             "\tstatus VARCHAR(24) DEFAULT 'open' NOT NULL, \n"
             "\tversion INTEGER DEFAULT '1' NOT NULL, \n"
             '\tcreated_at DATETIME NOT NULL, \n'
             '\tupdated_at DATETIME NOT NULL, \n'
             '\tPRIMARY KEY (id), \n'
             '\tCONSTRAINT uq_delivery_milestone_project_title UNIQUE (project_id, title), \n'
             '\tCONSTRAINT uq_delivery_milestone_id_project UNIQUE (id, project_id), \n'
             "\tCONSTRAINT ck_delivery_milestone_status CHECK (status in ('open', 'closed')), \n"
             '\tCONSTRAINT ck_delivery_milestone_version CHECK (version >= 1), \n'
             '\tFOREIGN KEY(project_id) REFERENCES delivery_projects (id) ON DELETE CASCADE\n'
             ')'),
        ),
    )),
    'delivery_tasks': frozenset((
        (
            'index',
            'ix_delivery_tasks_assignee_status',
            ('CREATE INDEX ix_delivery_tasks_assignee_status ON delivery_tasks (assignee_user_id, '
             'status)'),
        ),
        (
            'index',
            'ix_delivery_tasks_project_committed_status',
            ('CREATE INDEX ix_delivery_tasks_project_committed_status ON delivery_tasks '
             '(project_id, committed, status)'),
        ),
        (
            'index',
            'ix_delivery_tasks_project_milestone',
            ('CREATE INDEX ix_delivery_tasks_project_milestone ON delivery_tasks (project_id, '
             'milestone_id)'),
        ),
        (
            'index',
            'ix_delivery_tasks_project_status',
            'CREATE INDEX ix_delivery_tasks_project_status ON delivery_tasks (project_id, status)',
        ),
        (
            'table',
            'delivery_tasks',
            ('CREATE TABLE delivery_tasks (\n'
             '\tid INTEGER NOT NULL, \n'
             '\tproject_id INTEGER NOT NULL, \n'
             '\tmilestone_id INTEGER, \n'
             '\ttitle VARCHAR(240) NOT NULL, \n'
             "\tdescription TEXT DEFAULT '' NOT NULL, \n"
             "\tweight INTEGER DEFAULT '1' NOT NULL, \n"
             '\tcommitted BOOLEAN DEFAULT false NOT NULL, \n'
             '\tassignee_user_id INTEGER, \n'
             "\tstatus VARCHAR(24) DEFAULT 'todo' NOT NULL, \n"
             '\tsubmitted_by_user_id INTEGER, \n'
             '\tsubmitted_at DATETIME, \n'
             '\taccepted_by_user_id INTEGER, \n'
             '\taccepted_at DATETIME, \n'
             "\treopen_count INTEGER DEFAULT '0' NOT NULL, \n"
             "\tversion INTEGER DEFAULT '1' NOT NULL, \n"
             '\tcreated_at DATETIME NOT NULL, \n'
             '\tupdated_at DATETIME NOT NULL, \n'
             '\tPRIMARY KEY (id), \n'
             '\tCONSTRAINT fk_delivery_task_milestone FOREIGN KEY(milestone_id, project_id) '
             'REFERENCES delivery_milestones (id, project_id) ON DELETE RESTRICT, \n'
             "\tCONSTRAINT ck_delivery_task_status CHECK (status in ('todo', 'in_progress', "
             "'in_review', 'accepted')), \n"
             '\tCONSTRAINT ck_delivery_task_weight CHECK (weight > 0 AND weight <= 1000), \n'
             '\tCONSTRAINT ck_delivery_task_version CHECK (version >= 1), \n'
             '\tCONSTRAINT ck_delivery_task_reopen_count CHECK (reopen_count >= 0), \n'
             "\tCONSTRAINT ck_delivery_task_submitted_fields CHECK (status not in ('in_review', "
             "'accepted') or (submitted_by_user_id is not null and submitted_at is not null)), \n"
             "\tCONSTRAINT ck_delivery_task_accepted_fields CHECK ((status <> 'accepted' and "
             "accepted_by_user_id is null and accepted_at is null) or (status = 'accepted' and "
             'accepted_by_user_id is not null and accepted_at is not null)), \n'
             '\tCONSTRAINT ck_delivery_task_no_self_accept CHECK (accepted_by_user_id is null or '
             'submitted_by_user_id is null or accepted_by_user_id <> submitted_by_user_id), \n'
             '\tFOREIGN KEY(project_id) REFERENCES delivery_projects (id) ON DELETE CASCADE, \n'
             '\tFOREIGN KEY(assignee_user_id) REFERENCES users (id) ON DELETE RESTRICT, \n'
             '\tFOREIGN KEY(submitted_by_user_id) REFERENCES users (id) ON DELETE RESTRICT, \n'
             '\tFOREIGN KEY(accepted_by_user_id) REFERENCES users (id) ON DELETE RESTRICT\n'
             ')'),
        ),
    )),
    'delivery_scope_baselines': frozenset((
        (
            'index',
            'ix_delivery_baselines_project_sequence',
            ('CREATE INDEX ix_delivery_baselines_project_sequence ON delivery_scope_baselines '
             '(project_id, sequence)'),
        ),
        (
            'table',
            'delivery_scope_baselines',
            ('CREATE TABLE delivery_scope_baselines (\n'
             '\tid INTEGER NOT NULL, \n'
             '\tproject_id INTEGER NOT NULL, \n'
             '\tsequence INTEGER NOT NULL, \n'
             '\tcommitted_weight BIGINT NOT NULL, \n'
             '\tcommitted_task_count INTEGER NOT NULL, \n'
             "\ttask_ids_json TEXT DEFAULT '[]' NOT NULL, \n"
             "\treason TEXT DEFAULT '' NOT NULL, \n"
             '\tcreated_by_user_id INTEGER NOT NULL, \n'
             '\tcreated_at DATETIME NOT NULL, \n'
             '\tPRIMARY KEY (id), \n'
             '\tCONSTRAINT uq_delivery_baseline_project_sequence UNIQUE (project_id, sequence), \n'
             '\tCONSTRAINT ck_delivery_baseline_sequence CHECK (sequence >= 1), \n'
             '\tCONSTRAINT ck_delivery_baseline_committed_weight CHECK (committed_weight >= 0), \n'
             '\tCONSTRAINT ck_delivery_baseline_task_count CHECK (committed_task_count >= 0), \n'
             '\tFOREIGN KEY(project_id) REFERENCES delivery_projects (id) ON DELETE CASCADE, \n'
             '\tFOREIGN KEY(created_by_user_id) REFERENCES users (id) ON DELETE RESTRICT\n'
             ')'),
        ),
    )),
    'delivery_scope_events': frozenset((
        (
            'index',
            'ix_delivery_scope_events_project_created',
            ('CREATE INDEX ix_delivery_scope_events_project_created ON delivery_scope_events '
             '(project_id, created_at, id)'),
        ),
        (
            'index',
            'ix_delivery_scope_events_task',
            'CREATE INDEX ix_delivery_scope_events_task ON delivery_scope_events (task_id)',
        ),
        (
            'table',
            'delivery_scope_events',
            ('CREATE TABLE delivery_scope_events (\n'
             '\tid INTEGER NOT NULL, \n'
             '\tproject_id INTEGER NOT NULL, \n'
             '\ttask_id INTEGER, \n'
             '\ttask_title VARCHAR(240), \n'
             '\tkind VARCHAR(32) NOT NULL, \n'
             '\tactor_user_id INTEGER NOT NULL, \n'
             '\tfrom_weight INTEGER, \n'
             '\tto_weight INTEGER, \n'
             '\tfrom_status VARCHAR(24), \n'
             '\tto_status VARCHAR(24), \n'
             '\tcommitted_weight_after BIGINT NOT NULL, \n'
             "\treason TEXT DEFAULT '' NOT NULL, \n"
             '\tcreated_at DATETIME NOT NULL, \n'
             '\tPRIMARY KEY (id), \n'
             "\tCONSTRAINT ck_delivery_scope_event_kind CHECK (kind in ('baseline_set', "
             "'task_committed', 'task_uncommitted', 'weight_changed', 'task_removed', "
             "'reopened')), \n"
             '\tCONSTRAINT ck_delivery_scope_event_committed_weight_after CHECK '
             '(committed_weight_after >= 0), \n'
             '\tFOREIGN KEY(project_id) REFERENCES delivery_projects (id) ON DELETE CASCADE, \n'
             '\tFOREIGN KEY(task_id) REFERENCES delivery_tasks (id) ON DELETE SET NULL, \n'
             '\tFOREIGN KEY(actor_user_id) REFERENCES users (id) ON DELETE RESTRICT\n'
             ')'),
        ),
    )),
    'delivery_repo_links': frozenset((
        (
            'table',
            'delivery_repo_links',
            ('CREATE TABLE delivery_repo_links (\n'
             '\tid INTEGER NOT NULL, \n'
             '\tproject_id INTEGER NOT NULL, \n'
             '\tprovider VARCHAR(32) NOT NULL, \n'
             '\tprovider_repo_id VARCHAR(64) NOT NULL, \n'
             '\tprovider_repo_name VARCHAR(200), \n'
             '\treserved_by_user_id INTEGER NOT NULL, \n'
             "\tversion INTEGER DEFAULT '1' NOT NULL, \n"
             '\tcreated_at DATETIME NOT NULL, \n'
             '\tupdated_at DATETIME NOT NULL, \n'
             '\tPRIMARY KEY (id), \n'
             '\tCONSTRAINT uq_delivery_repo_link_project UNIQUE (project_id), \n'
             '\tCONSTRAINT uq_delivery_repo_link_provider_repo UNIQUE (provider, '
             'provider_repo_id), \n'
             "\tCONSTRAINT ck_delivery_repo_link_provider CHECK (provider in ('github')), \n"
             '\tCONSTRAINT ck_delivery_repo_link_version CHECK (version >= 1), \n'
             '\tCONSTRAINT ck_delivery_repo_link_id_nonblank CHECK (length(trim(provider_repo_id)) '
             '> 0), \n'
             '\tFOREIGN KEY(project_id) REFERENCES delivery_projects (id) ON DELETE CASCADE, \n'
             '\tFOREIGN KEY(reserved_by_user_id) REFERENCES users (id) ON DELETE RESTRICT\n'
             ')'),
        ),
    )),
    'platform_idempotency_keys': frozenset((
        (
            'index',
            'ix_platform_idempotency_created_at',
            ('CREATE INDEX ix_platform_idempotency_created_at ON platform_idempotency_keys '
             '(created_at)'),
        ),
        (
            'table',
            'platform_idempotency_keys',
            ('CREATE TABLE platform_idempotency_keys (\n'
             '\tid INTEGER NOT NULL, \n'
             '\tuser_id INTEGER NOT NULL, \n'
             '\t"key" VARCHAR(200) NOT NULL, \n'
             '\tmethod VARCHAR(8) NOT NULL, \n'
             '\troute VARCHAR(200) NOT NULL, \n'
             '\trequest_hash VARCHAR(64) NOT NULL, \n'
             '\tresponse_status INTEGER NOT NULL, \n'
             '\tresponse_body_json TEXT NOT NULL, \n'
             '\tcreated_at DATETIME NOT NULL, \n'
             '\tPRIMARY KEY (id), \n'
             '\tCONSTRAINT uq_platform_idempotency_user_key UNIQUE (user_id, "key"), \n'
             '\tCONSTRAINT ck_platform_idempotency_key_nonblank CHECK (length(trim(key)) > 0), \n'
             '\tCONSTRAINT ck_platform_idempotency_response_status CHECK (response_status >= 100 '
             'and response_status <= 599), \n'
             '\tFOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE\n'
             ')'),
        ),
    )),
})
