from app.schema import output_schemas_for_step, recalculate_scenario_schemas


def test_join_additional_outputs_keep_source_table_schemas():
    schema_by_output = {
        "main": ["ID", "Name", "Amount"],
        "lookup": ["ID", "Status"],
    }
    step = {
        "type": "data_join",
        "inputs": {"left": "main", "right": "lookup"},
        "output": "joined",
        "settings": {
            "left_columns_mode": "all",
            "right_columns_mode": "all",
            "right_suffix": "_right",
            "unmatched_output": "missing_lookup",
            "right_unmatched_output": "missing_main",
        },
    }
    primary = ["ID", "Name", "Amount", "ID_right", "Status"]
    outputs = output_schemas_for_step(step, primary, schema_by_output)

    assert outputs["joined"] == primary
    assert outputs["missing_lookup"] == ["ID", "Name", "Amount"]
    assert outputs["missing_main"] == ["ID", "Status"]
    assert "Name" not in outputs["missing_main"]
    assert "Amount" not in outputs["missing_main"]


def test_recalculate_keeps_right_unmatched_schema_independent_from_primary_join_schema():
    scenario = {
        "steps": [
            {
                "type": "csv_load",
                "output": "main",
                "inputs": {},
                "settings": {"discovered_columns": ["ID", "Name", "Amount"]},
            },
            {
                "type": "csv_load",
                "output": "lookup",
                "inputs": {},
                "settings": {"discovered_columns": ["ID", "Status"]},
            },
            {
                "type": "data_join",
                "output": "joined",
                "inputs": {"left": "main", "right": "lookup"},
                "settings": {
                    "keys": [{"left_column": "ID", "right_column": "ID"}],
                    "left_columns_mode": "all",
                    "right_columns_mode": "all",
                    "right_suffix": "_right",
                    "unmatched_output": "missing_lookup",
                    "right_unmatched_output": "missing_main",
                },
            },
            {
                "type": "filter_rows",
                "output": "filtered_missing_main",
                "inputs": {"source": "missing_main"},
                "settings": {},
            },
        ]
    }

    recalculate_scenario_schemas(scenario)

    assert scenario["steps"][2]["schema"] == ["ID", "Name", "Amount", "ID_right", "Status"]
    assert scenario["steps"][3]["schema"] == ["ID", "Status"]
