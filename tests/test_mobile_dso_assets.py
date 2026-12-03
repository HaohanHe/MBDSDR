# SPDX-License-Identifier: MIT
"""手机 DSO 资产必须逐字段导出唯一目录，并在回读时抓住篡改。"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from mbdsdr_ai.astronomy import dso
from scripts import build_mobile_sky_assets as exporter


@pytest.fixture(scope="module")
def exported(tmp_path_factory):
    out = tmp_path_factory.mktemp("mobile-dso")
    stats = exporter.build(str(out))
    exporter._verify(str(out))
    payload = json.loads((out / "dso.json").read_text(encoding="utf-8"))
    source = json.loads(dso.DEFAULT_DSO_PATH.read_text(encoding="utf-8"))
    license_text = (out / "SKY_DATA_LICENSE.txt").read_text(encoding="utf-8")
    return out, stats, payload, source, license_text


def test_export_preserves_catalog_fields_nulls_and_provenance(exported):
    _out, stats, mobile, source, license_text = exported
    required = {
        "name", "name_en", "zh_name", "dso_type", "ra_deg", "dec_deg",
        "magnitude", "size_arcmin", "size_minor_arcmin", "axis_ratio",
        "position_angle_deg", "constellation", "distance_pc", "source",
        "source_url", "source_license", "attribution", "source_file",
        "source_row", "source_name", "catalog_type", "magnitude_band",
        "magnitude_source", "size_source", "axis_ratio_source",
        "position_angle_source", "parallax_mas", "distance_uncertainty_pc",
        "distance_source", "zh_name_source", "zh_name_ref",
    }
    assert len(mobile["objects"]) == len(source["objects"])
    for obj, original in zip(mobile["objects"], source["objects"], strict=True):
        assert required <= set(obj)
        assert {key: obj[key] for key in original} == original
        assert obj["source"] == source["meta"]["source"]
        assert obj["source_url"] == source["meta"]["source_url"]
        assert obj["source_license"] == source["meta"]["source_license"]
        assert obj["attribution"] == source["meta"]["attribution"]
    # 整份复制保证 null 原样保留；源头自校验同时保证没有 0/99 冒充未知。
    dso._validate_payload(source)
    assert any(obj["distance_pc"] is None for obj in mobile["objects"])
    assert any(obj["position_angle_deg"] is None for obj in mobile["objects"])
    assert any(obj["size_minor_arcmin"] is None for obj in mobile["objects"])

    meta = mobile["meta"]
    assert meta["schema"] == "mbdsdr.mobile.dso.v1"
    assert meta["source_schema"] == source["meta"]["schema"]
    assert meta["source"] == source["meta"]["source"]
    assert meta["license"] == source["meta"]["source_license"]
    assert meta["source_url"] == source["meta"]["source_url"]
    assert meta["attribution"] == source["meta"]["attribution"]
    assert meta["count"] == len(source["objects"]) == stats["dsos"]
    assert meta["source_data_sha256"] == source["meta"]["data_sha256"]
    assert meta["generated_utc"].endswith("Z")
    assert stats["bytes"]["dso.json"] > 0
    assert source["meta"]["source"] in license_text
    assert source["meta"]["source_license"] in license_text
    assert source["meta"]["attribution"] in license_text


def test_checked_in_asset_matches_unique_catalog():
    out = Path(exporter._ROOT) / "mobile" / "assets" / "sky"
    exporter._verify(str(out))
    mobile = json.loads((out / "dso.json").read_text(encoding="utf-8"))
    source = json.loads(dso.DEFAULT_DSO_PATH.read_text(encoding="utf-8"))
    assert mobile["meta"]["count"] == len(source["objects"])
    for obj, original in zip(mobile["objects"], source["objects"], strict=True):
        assert {key: obj[key] for key in original} == original


@pytest.mark.parametrize("fault", ["count", "ra", "type", "license"])
def test_verify_rejects_corrupt_export(exported, fault):
    out, _stats, pristine, _source, _license_text = exported
    payload = copy.deepcopy(pristine)
    expected = {
        "count": "计数不符",
        "ra": "ra_deg 与唯一目录不一致",
        "type": "dso_type 与唯一目录不一致",
        "license": "meta.license 与唯一目录不一致",
    }
    if fault == "count":
        payload["meta"]["count"] += 1
    elif fault == "ra":
        payload["objects"][0]["ra_deg"] += 0.01
    elif fault == "type":
        payload["objects"][0]["dso_type"] = "not_a_render_type"
    else:
        payload["meta"]["license"] = "unknown"
    (out / "dso.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(SystemExit) as caught:
        exporter._verify(str(out))
    assert expected[fault] in str(caught.value)
