from agent_quota_router.yamlutil import parse_yaml


def test_parse_nested_mapping_and_list():
    data = parse_yaml(
        """
pools:
  - name: quill
    remaining_pct: 42
    skills:
      - coding
      - writing
    cost: 1.0
weights:
  remaining: 0.5
"""
    )
    assert data["pools"][0]["name"] == "quill"
    assert data["pools"][0]["remaining_pct"] == 42
    assert data["pools"][0]["skills"] == ["coding", "writing"]
    assert data["weights"]["remaining"] == 0.5
