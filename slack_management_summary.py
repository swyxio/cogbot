#!/usr/bin/env python3
"""
Slack Digest Management Summary — uses Devin CLI to generate management insights

This script takes a Slack digest JSON file and uses the Devin CLI to generate
a comprehensive management summary including:
- Employee activity and contributions
- Direct asks for Shawn Wang
- Tone and interpersonal dynamics
- Outstanding todo items and follow-ups
- Key decisions and blockers

Usage:
    python3 slack_management_summary.py slack_digest_20260209_1046.json
    python3 slack_management_summary.py --json-file slack_digest_20260209_1046.json --output summary.md
    python3 slack_management_summary.py --json-file digest.json --model sonnet
    python3 slack_management_summary.py --json-file digest.json --prompt-file custom_prompt.txt
"""

import argparse
import json
import subprocess
import sys
import time
from datetime import datetime, timezone

from pathlib import Path


DEFAULT_PROMPT = """You are an executive assistant analyzing Slack conversation data for Shawn Wang (swyx), who is the founder/CEO. Your task is to provide a comprehensive management summary that helps him stay on top of his team's activities and his own action items.

CONTEXT: Shawn uses a "mute/unmute/aside" communication pattern with Devin (AI assistant). When he says "mute" or "sleep", he's pausing Devin's participation. "unmute" resumes it. "aside" means he's talking to humans while Devin is muted. This is his focus-management system.

Please analyze the following Slack digest JSON and provide a structured summary with these sections:

## 1. EXECUTIVE SUMMARY
- High-level overview of activity across all workspaces
- Most active threads/topics
- Overall team velocity and engagement level
- Workload distribution (who's overloaded, who's quiet)

## 2. SHAWN'S ACTION ITEMS (CRITICAL)
List every explicit or implicit ask directed at Shawn Wang (@Shawn Wang, swyx, or "you" when addressing him). Categorize by decision type:

**🟢 Quick Decisions** (yes/no or simple approval needed):
- What: brief description
- From: who asked
- Timeline: when needed

**🔴 Deep Input Required** (needs strategic thinking or significant work):
- What: brief description
- From: who asked
- Context: why it matters
- Suggested approach: brief recommendation

**⚪ FYI / No Action** (heads up only):
- What: information shared
- From: who shared it

## 3. EMPLOYEE ACTIVITY & CONTRIBUTIONS
For each team member who was active:
- **Current focus**: what they're working on
- **Key outputs**: decisions, deliverables, completions
- **Blockers they're facing**: what's slowing them down
- **Escalations**: what they raised to leadership level
- **Collaboration patterns**: who they're working with most

Note anyone unusually quiet who should probably be engaged.

## 4. DEVIN/AI ACTIVITY (Workstream)
Track AI assistant interactions:
- Major implementations or changes made by Devin
- Tasks Shawn delegated to Devin
- Devin blockers or restart situations (e.g., "pull in main", "fix the...")
- Design preferences or rules established for Devin to remember

## 5. FINANCIAL & BUDGET PULSE
Capture money-related items:
- Costs discussed (venues, vendors, quotes)
- Payment issues or outstanding invoices
- Sponsor revenue confirmations or concerns
- Budget decisions pending

## 6. EXTERNAL STAKEHOLDER ACTIVITY
Partners, sponsors, vendors separate from internal team:
- Sponsor confirmations or problems (Microsoft, Google, Block, etc.)
- Vendor negotiations (hotels, venues, services)
- Partner conference activity (Singapore organizers)
- External deadlines affecting the business

## 7. PROJECT & WORKSTREAM STATUS
Major initiatives mentioned:
- **Europe Event**: press release, speaker announcements, website
- **World's Fair 2026**: planning, badge design, logistics
- **NY Venue**: negotiation status, decision needed
- **Singapore Partner Conf**: support being provided
- **Miami/Singapore**: promotion via newsletter

For each: progress % (if inferable), blockers, next milestone, owner

## 8. INTERPERSONAL DYNAMICS & TONE (Sensitive)
- **Tensions brewing**: frustration, exclusion, disagreement
- **Positive signals**: strong collaboration, appreciation, momentum
- **Communication patterns**: dominating voices, ignored messages, response delays
- **Hiring/interview concerns**: red flags on candidates or process issues

Be specific about who and what, but diplomatic in phrasing.

## 9. OUTSTANDING TODOS & FOLLOW-UPS
Group by urgency:

**This Weekend/TODAY:**
- Item, owner, blocker if any

**This Week:**
- Item, owner, dependencies

**Waiting On:**
- Who's waiting, for what, from whom

**Stalled/At Risk:**
- What, why, how long it's been stuck

## 10. KEY DECISIONS MADE
- Decision made
- Who was involved
- Implications/what it enables

## 11. RISKS & ESCALATIONS
Issues needing attention:
- **Timeline risks**: deadlines at risk
- **Financial risks**: cash flow, cost overruns
- **External Relationship risks**: sponsor or partner issues
- **Internal Relationship risks**: team dynamics issues
- **Operational risks**: capacity, hiring, process gaps

## 12. RECOMMENDED PRIORITIES FOR SHAWN
Ranked by impact × urgency:

1. **Do Today** (if not done, bad things happen)
2. **Do This Week** (significant downstream impact)
3. **Review/Monitor** (keep eye on, maybe delegate)
4. **Delegate** (someone else should handle)

For each, include: what, why it matters, suggested approach.

---

**Formatting rules:**
- Use 🔴 for critical/blocking items, 🟡 for caution/watch, ✅ for wins
- Include actual Slack timestamps (e.g., "thursday 1:54pm") when relevant
- Be concise but specific — names, dollar amounts, dates when available
- If a thread shows iterative work (like design back-and-forth), summarize the outcome rather than each step"""


def load_json_file(json_path: str) -> dict:
    """Load and parse the Slack digest JSON file."""
    path = Path(json_path)
    if not path.exists():
        print(f"Error: File not found: {json_path}", file=sys.stderr)
        sys.exit(1)
    
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except json.JSONDecodeError as e:
        print(f"Error: Invalid JSON in {json_path}: {e}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"Error reading file: {e}", file=sys.stderr)
        sys.exit(1)


def log_performance(input_len: int, output_len: int, latency: float, model: str, backend: str):
    """Log performance metrics to a JSON file."""
    log_file = Path(__file__).resolve().parent / "performance_logs.json"
    
    log_entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "input_length": input_len,
        "output_length": output_len,
        "latency_seconds": round(latency, 3),
        "model": model,
        "backend": backend
    }
    
    logs = []
    if log_file.exists():
        try:
            logs = json.loads(log_file.read_text(encoding='utf-8'))
            if not isinstance(logs, list):
                logs = []
        except Exception:
            logs = []
            
    logs.append(log_entry)
    log_file.write_text(json.dumps(logs, indent=2), encoding='utf-8')


def run_devin_summary(prompt: str, json_content: str, model: str | None = None, backend: str = "windsurf") -> tuple[str, float]:
    """Call Devin CLI with the prompt and JSON content to generate summary.
    Returns (summary, latency)."""
    
    # Construct the full prompt with JSON content
    full_prompt = f"{prompt}\n\n---\n\nSLACK DIGEST JSON DATA:\n\n{json_content}"
    
    # Build the devin command
    cmd = [
        "devin",
        "--print",  # Non-interactive mode
        "--backend", backend,
    ]
    
    if model:
        cmd.extend(["--model", model])
    
    # Add the prompt separator and prompt
    cmd.extend(["--", full_prompt])
    
    start_time = time.time()
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=300,  # 5 minute timeout
            encoding='utf-8'
        )
        latency = time.time() - start_time
        
        if result.returncode != 0:
            error_msg = result.stderr.strip() if result.stderr else "Unknown error"
            print(f"Devin CLI error (exit code {result.returncode}): {error_msg}", file=sys.stderr)
            sys.exit(1)
        
        return result.stdout, latency
        
    except subprocess.TimeoutExpired:
        print("Error: Devin CLI timed out after 5 minutes", file=sys.stderr)
        sys.exit(1)
    except FileNotFoundError:
        print("Error: 'devin' CLI not found. Please install it first.", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"Error running Devin CLI: {e}", file=sys.stderr)
        sys.exit(1)


def main():
    parser = argparse.ArgumentParser(
        description="Generate a management summary from Slack digest JSON using Devin CLI",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  %(prog)s slack_digest_20260209_1046.json
  %(prog)s --json-file digest.json --output summary.md
  %(prog)s --json-file digest.json --model sonnet --backend anthropic
  %(prog)s --json-file digest.json --prompt-file custom_prompt.txt
        """
    )
    
    parser.add_argument(
        "json_file",
        nargs="?",
        help="Path to the Slack digest JSON file"
    )
    parser.add_argument(
        "--json-file", "-j",
        dest="json_file_arg",
        metavar="FILE",
        help="Path to the Slack digest JSON file (alternative to positional arg)"
    )
    parser.add_argument(
        "--output", "-o",
        metavar="FILE",
        help="Output file path (default: auto-named file in outputs/)"
    )
    parser.add_argument(
        "--model", "-m",
        metavar="MODEL",
        # default="claude-opus-4.6",
        # default="gemini-3-pro",
        # default="claude-sonnet-4.5",
        default="gemini-3-flash",
        choices=["claude-opus-4.5", "claude-opus-4.6", "claude-sonnet-4", "claude-sonnet-4.5", "gemini-3-flash", "gemini-3-pro", "gpt-5.2", "swe-1.5", "swe-1.5-free"],
        help="Model to use. Default: backend's default"
    )
    parser.add_argument(
        "--backend", "-b",
        metavar="BACKEND",
        default="windsurf",
        choices=["windsurf", "openai", "anthropic", "dummy"],
        help="Backend to use (default: windsurf)"
    )
    parser.add_argument(
        "--prompt-file", "-p",
        metavar="FILE",
        help="Custom prompt file (default: built-in management prompt)"
    )
    parser.add_argument(
        "--json-only",
        action="store_true",
        help="Output just the JSON content for piping to other tools"
    )
    
    args = parser.parse_args()
    
    # Determine JSON file path
    json_path = args.json_file_arg or args.json_file
    if not json_path:
        parser.error("Must provide JSON file path as positional argument or --json-file")
    
    # Load the JSON file
    try:
        digest_data = load_json_file(json_path)
    except SystemExit:
        # load_json_file calls sys.exit(1) on failure, 
        # but we catch it here to be explicit or if we want to handle it differently
        raise
    
    # If --json-only, just output the formatted JSON and exit
    if args.json_only:
        json_output = json.dumps(digest_data, indent=2, ensure_ascii=False)
        if args.output:
            try:
                Path(args.output).write_text(json_output, encoding='utf-8')
                print(f"JSON written to {args.output}", file=sys.stderr)
            except Exception as e:
                print(f"Error writing to output file: {e}", file=sys.stderr)
                sys.exit(1)
        else:
            print(json_output)
        sys.exit(0)
    
    # Load custom prompt or use default
    if args.prompt_file:
        try:
            prompt = Path(args.prompt_file).read_text(encoding='utf-8')
        except Exception as e:
            print(f"Error reading prompt file: {e}", file=sys.stderr)
            sys.exit(1)
    else:
        prompt = DEFAULT_PROMPT
    
    # Convert JSON to string for the prompt
    json_content = json.dumps(digest_data, indent=2, ensure_ascii=False)
    
    print(f"Generating management summary for {json_path}...", file=sys.stderr)
    print(f"Using backend: {args.backend}" + (f", model: {args.model}" if args.model else ""), file=sys.stderr)
    
    # Generate summary via Devin CLI
    summary, latency = run_devin_summary(prompt, json_content, model=args.model, backend=args.backend)
    
    # Log performance
    log_performance(
        input_len=len(prompt) + len(json_content),
        output_len=len(summary),
        latency=latency,
        model=args.model or "default",
        backend=args.backend
    )
    
    # Determine output path
    if args.output:
        out_path = Path(args.output)
    else:
        # Build descriptive filename from digest metadata
        ws_names = [w.get("workspace_name", "") for w in digest_data.get("workspaces", [])]
        ws_slug = "_".join(sorted(ws_names)) if ws_names else "all"
        time_range = digest_data.get("time_range", {})
        start_str = time_range.get("start", "")
        end_str = time_range.get("end", "")
        # Parse ISO end timestamp to compact stamp
        try:
            from datetime import datetime as _dt
            end_stamp = _dt.fromisoformat(end_str).strftime("%Y%m%d_%H%M")
        except (ValueError, TypeError):
            from datetime import datetime as _dt, timezone as _tz
            end_stamp = _dt.now(_tz.utc).strftime("%Y%m%d_%H%M")
        script_dir = Path(__file__).resolve().parent
        out_dir = script_dir / "outputs"
        out_dir.mkdir(exist_ok=True)
        out_path = out_dir / f"slack_summary_{ws_slug}_{end_stamp}.md"

    # Write summary to file
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(summary, encoding='utf-8')
    print(f"\n✅ Management summary written to {out_path}", file=sys.stderr)


if __name__ == "__main__":
    main()
