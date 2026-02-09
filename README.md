# Slack Daily Digest

A Python tool that extracts and organizes Slack messages from multiple workspaces within a specified time window, outputting structured JSON data with thread grouping and user-friendly formatting.

## Overview

This tool uses the `agent-slack` CLI to fetch messages from configured Slack workspaces, filters them by precise timestamp boundaries, groups messages by threads, and outputs a comprehensive digest with human-readable timestamps and resolved usernames.

## Features

- **Multi-workspace support** - Fetch messages from all or specific Slack workspaces
- **Precise time filtering** - Exact Unix timestamp boundaries for accurate date ranges
- **Thread grouping** - Automatically groups related messages into threads
- **User resolution** - Converts user IDs to display names
- **Human-readable timestamps** - Formats times like "yesterday 5pm" or "3:30am today"
- **JSON output** - Structured data perfect for programmatic consumption
- **Flexible time specifications** - Use relative durations (12h, 3d, 1w) or absolute datetime strings

## Prerequisites

- Python 3.8+
- `agent-slack` CLI tool installed and configured
- Authenticated Slack workspaces (run `agent-slack auth whoami` to verify)

## Installation

1. Clone this repository
2. Ensure `agent-slack` is installed and working:
   ```bash
   agent-slack auth whoami
   ```
3. Make the script executable:
   ```bash
   chmod +x slack_daily_digest.py
   ```

## Usage

### Basic Usage

```bash
# Last 24 hours (default)
python3 slack_daily_digest.py

# Last 12 hours
python3 slack_daily_digest.py --since 12h

# Last 3 days
python3 slack_daily_digest.py --since 3d

# Last 90 minutes
python3 slack_daily_digest.py --since 90m
```

### Advanced Usage

```bash
# Specific time range
python3 slack_daily_digest.py --start "2026-02-08T10:00" --end "2026-02-09T10:00"

# Specific workspaces only
python3 slack_daily_digest.py --workspaces "https://internal-aie.slack.com" "https://smolai.slack.com"

# All configured workspaces
python3 slack_daily_digest.py --all

# Custom output file
python3 slack_daily_digest.py --output /tmp/digest.json

# Increase message limit per workspace
python3 slack_daily_digest.py --limit 200
```

### Configuration

Edit the `DEFAULT_WORKSPACES` list in the script to change which workspaces are scanned by default:

```python
DEFAULT_WORKSPACES = [
    "https://internal-aie.slack.com",
    "https://aidotengineer.slack.com",
]
```

## Command Line Options

| Option | Description |
|--------|-------------|
| `--since` | Lookback duration (e.g., 12h, 3d, 1w, 90m). Overrides `--start` |
| `--start` | Start datetime (ISO-ish format). Default: now - 24h |
| `--end` | End datetime (ISO-ish format). Default: now |
| `--workspaces` | Specific workspace URLs to include |
| `--all` | Scan ALL configured workspaces |
| `--limit` | Max messages per workspace (default: 100) |
| `--output` | Output file path (auto-generated if not specified) |

## Output Format

The tool outputs JSON with the following structure:

```json
{
  "generated_at": "2026-02-09T15:30:00Z",
  "time_range": {
    "start": "2026-02-08T15:30:00Z",
    "end": "2026-02-09T15:30:00Z"
  },
  "local_timezone": "America/Los_Angeles",
  "total_messages": 45,
  "total_threads": 12,
  "workspaces": [
    {
      "workspace_url": "https://internal-aie.slack.com",
      "workspace_name": "Internal AI Engineering",
      "message_count": 25,
      "thread_count": 8,
      "threads": [
        {
          "thread_id": "1770617001.032399",
          "thread_name": "Discussion about the new feature rollout…",
          "start_time": "yesterday 5pm",
          "end_time": "yesterday 6pm",
          "message_count": 5,
          "channel": "#general",
          "messages": [
            {
              "username": "Alice Smith",
              "text": "What's the status of the new feature?",
              "channel": "#general"
            }
          ]
        }
      ]
    }
  ]
}
```

## Time Format Support

### Relative Durations
- `12h` - 12 hours
- `3d` - 3 days  
- `1w` - 1 week
- `90m` - 90 minutes

### Absolute Datetime Formats
- `2026-02-08T10:00:00`
- `2026-02-08T10:00`
- `2026-02-08 10:00:00`
- `2026-02-08 10:00`
- `2026-02-08`

## Examples

### Daily Report Generation
```bash
# Generate yesterday's digest and save to a dated file
python3 slack_daily_digest.py --since 1d --output "reports/digest_$(date +%Y%m%d).json"
```

### Workspace-Specific Analysis
```bash
# Analyze activity in specific workspaces for the past week
python3 slack_daily_digest.py --since 1w --workspaces "https://internal-aie.slack.com"
```

### High-Volume Data Collection
```bash
# Collect more messages for comprehensive analysis
python3 slack_daily_digest.py --since 3d --limit 500 --all
```

## Troubleshooting

### No Workspaces Found
```bash
ERROR: No workspaces found. Run `agent-slack auth whoami` to check.
```
- Ensure `agent-slack` is properly authenticated
- Run `agent-slack auth whoami` to verify workspace access

### Workspace Not Found
```bash
ERROR: None of the specified workspaces found: [...]
```
- Check workspace URLs are correct and accessible
- Use `agent-slack auth whoami` to list available workspaces

### Time Zone Issues
The tool automatically detects your local timezone for human-readable timestamps. If you see incorrect times, check your system timezone settings.

## Dependencies

- Python 3.8+ (standard library only)
- `agent-slack` CLI tool (external dependency)

## License

This project is provided as-is for internal use.
