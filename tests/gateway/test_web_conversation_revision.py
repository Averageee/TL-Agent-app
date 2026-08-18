from gateway.platforms.api_server import APIServerAdapter


def test_web_conversation_revision_is_stable_and_changes_with_data():
    data = [{"id": "task-1", "title": "First"}]
    revision = APIServerAdapter._web_conversation_revision(data)

    assert revision == APIServerAdapter._web_conversation_revision(list(data))
    assert revision != APIServerAdapter._web_conversation_revision(
        [{"id": "task-1", "title": "Updated"}]
    )


def test_stale_task_only_write_preserves_existing_folders():
    existing = [
        {"__tlTaskFolder": True, "id": "folder-a", "name": "Important"},
        {"id": "task-1", "title": "First"},
    ]
    incoming = [{"id": "task-1", "title": "Updated"}]

    merged = APIServerAdapter._merge_web_conversation_folders(existing, incoming, set())

    assert merged == [
        {"id": "task-1", "title": "Updated"},
        {"__tlTaskFolder": True, "id": "folder-a", "name": "Important"},
    ]


def test_explicit_folder_deletion_removes_only_requested_folder():
    existing = [
        {"__tlTaskFolder": True, "id": "folder-a", "name": "A"},
        {"__tlTaskFolder": True, "id": "folder-b", "name": "B"},
    ]

    merged = APIServerAdapter._merge_web_conversation_folders(existing, [], {"folder-a"})

    assert merged == [{"__tlTaskFolder": True, "id": "folder-b", "name": "B"}]


def test_incoming_folder_replaces_same_id_and_preserves_other_existing_folders():
    existing = [
        {"__tlTaskFolder": True, "id": "folder-a", "name": "Old"},
        {"__tlTaskFolder": True, "id": "folder-b", "name": "Keep"},
    ]
    incoming = [{"__tlTaskFolder": True, "id": "folder-a", "name": "Renamed"}]

    merged = APIServerAdapter._merge_web_conversation_folders(existing, incoming, set())

    assert merged == [
        {"__tlTaskFolder": True, "id": "folder-a", "name": "Renamed"},
        {"__tlTaskFolder": True, "id": "folder-b", "name": "Keep"},
    ]
