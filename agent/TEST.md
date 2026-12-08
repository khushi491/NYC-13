# Test Suite Instructions

The complete test suite guide and execution instructions are available in the root [TEST.md](../TEST.md).

### Quick Start

```bash
# Run the complete offline validation test suite
.venv/bin/python validate_agent.py -v

# Run with live BigQuery and GCP integration (requires ADC credentials)
.venv/bin/python validate_agent.py --live -v

# Run the live interactive ADK Runner smoke test
.venv/bin/python test_agent.py
```
