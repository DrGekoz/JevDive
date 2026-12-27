# The cua-driver action catalogue

Every tool the pinned cua-driver (0.84, mcp --legacy-mcp) reports, classified once in
src/jevdive/decision/catalogue.py. Snapshot: src/jevdive/decision/driver_tools.json.

| tool | kind | needs | modelless | offerable | reason |
|---|---|---|---|---|---|
| get_window_state | read | pid, window_id | no | yes | - |
| get_desktop_state | read | - | no | yes | - |
| get_screen_size | read | - | yes | yes | - |
| get_cursor_position | read | - | yes | yes | - |
| list_windows | read | - | yes | yes | - |
| list_apps | read | - | yes | yes | - |
| zoom | read | pid, window_id, region | no | yes | - |
| parse_visual_regions | read | capture_id | no | yes | - |
| verify_state | read | pid, window_id, expect | no | yes | - |
| get_guide | read | topic | no | yes | - |
| check_permissions | read | - | no | yes | - |
| click | input | element_token | no | yes | element token comes from the latest get_window_state |
| double_click | input | element_token | no | yes | - |
| right_click | input | element_token | no | yes | - |
| type_text | input | text | yes | yes | typed text is composed and Allow-gated |
| set_value | input | element_token, value | no | yes | - |
| press_key | input | key | yes | yes | - |
| hotkey | input | keys | yes | yes | - |
| scroll | input | direction | yes | yes | - |
| drag | input | from, to | no | yes | - |
| invoke_menu | input | pid, window_id, path | no | yes | - |
| bring_to_front | window | pid | no | yes | - |
| launch_app | window | name | yes | yes | - |
| kill_app | window | pid | no | yes | - |
| set_window_frame | window | pid, window_id, frame | no | yes | - |
| debug_window_info | admin | pid | no | no | diagnostics only |
| clipboard_read | files | - | yes | yes | - |
| clipboard_write | files | text | no | yes | - |
| browser_set_input_files | files | ref, files | no | yes | absolute paths must be spoken by the user |
| browser_download | files | ref, directory | no | yes | the destination directory must be spoken by the user |
| browser_prepare | browser | - | no | yes | - |
| get_browser_state | browser | - | no | yes | - |
| browser_navigate | browser | tab_id, url | no | yes | - |
| browser_click | browser | tab_id, ref | no | yes | - |
| browser_pointer | browser | tab_id, action | no | yes | - |
| browser_type | browser | tab_id, ref, text | no | yes | - |
| browser_select | browser | tab_id, ref, value | no | yes | - |
| browser_dialog | browser | tab_id, action | no | yes | - |
| browser_motion_policy | browser | tab_id, mode | no | yes | - |
| page | browser | pid, window_id, action | no | yes | - |
| run_script | batch | script | no | no | a script would bypass the per-action guard |
| run_steps | batch | steps | no | no | a batch would bypass the per-action guard |
| get_config | admin | - | no | no | driver administration |
| set_config | admin | - | no | no | driver administration |
| start_session | admin | - | no | no | driver administration |
| end_session | admin | - | no | no | driver administration |
| get_session | admin | - | no | no | driver administration |
| list_sessions | admin | - | no | no | driver administration |
| get_agent_cursor_state | admin | - | no | no | driver administration |
| set_agent_cursor_enabled | admin | - | no | no | driver administration |
| set_agent_cursor_theme | admin | - | no | no | driver administration |
| set_agent_cursor_motion | admin | - | no | no | driver administration |
| set_agent_cursor_badge | admin | - | no | no | driver administration |
| move_cursor | admin | - | no | no | moves the driver's overlay cursor, not the user's |
| start_recording | admin | - | no | no | driver administration |
| stop_recording | admin | - | no | no | driver administration |
| get_recording_state | admin | - | no | no | driver administration |
| install_extension | admin | - | no | no | driver administration |
| check_for_update | admin | - | no | no | driver administration |
| health_report | admin | - | no | no | driver diagnostics |

Totals: 60 tools, 39 offerable, 10 modelless, 21 withheld.
