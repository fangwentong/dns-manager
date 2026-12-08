from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import yaml

from dns_manager import dns_cli
from dns_manager.aliyun_dns_ops import AliyunDnsOps
from dns_manager.cloudflare_dns_ops import CloudflareDnsOps
from dns_manager.model import CloudflareDnsRecord, DnsRecord, NamecheapDnsRecord
from dns_manager.namecheap_dns_ops import NamecheapDnsOps


def test_load_conf_uses_safe_load(tmp_path):
    # FullLoader accepts !!python/tuple while safe_load rejects it, proving safe_load is used.
    bad = tmp_path / "tuple_tag.yml"
    bad.write_text("data: !!python/tuple [1, 2]\n", encoding="utf-8")
    with pytest.raises(yaml.YAMLError):
        dns_cli.load_namecheap_conf(str(bad))


def test_is_record_value_match_any_no_substring_bug():
    # Previously passing a single string caused `'1.2.3.4' in '11.2.3.4'` -> True.
    rec = DnsRecord(name="www", type="A", value="1.2.3.4", ttl=300)
    assert dns_cli._is_record_value_match_any(rec, "A", "11.2.3.4") is False
    assert dns_cli._is_record_value_match_any(rec, "A", "1.2.3.4") is True
    assert dns_cli._is_record_value_match_any(rec, "A", ["11.2.3.4", "1.2.3.4"]) is True

    # CNAME trailing dot and case normalization
    cname = DnsRecord(name="app", type="CNAME", value="Target.Example.Com.", ttl=300)
    assert dns_cli._is_record_value_match_any(cname, "CNAME", "target.example.com") is True


def test_has_conflict_protects_ns_soa_and_apex_mx_txt():
    apex_cname = DnsRecord(name="@", type="CNAME", value="edge.cdn.net", ttl=300)
    assert dns_cli.has_conflict(DnsRecord(name="@", type="A", value="1.2.3.4"), apex_cname) is True
    assert dns_cli.has_conflict(DnsRecord(name="@", type="MX", value="mail.example.com"), apex_cname) is False
    assert dns_cli.has_conflict(DnsRecord(name="@", type="TXT", value="v=spf1 ~all"), apex_cname) is False
    assert dns_cli.has_conflict(DnsRecord(name="@", type="NS", value="ns1.example.com"), apex_cname) is False
    assert dns_cli.has_conflict(DnsRecord(name="@", type="SOA", value="ns1.example.com"), apex_cname) is False

    sub_cname = DnsRecord(name="sub", type="CNAME", value="target.net", ttl=300)
    assert dns_cli.has_conflict(DnsRecord(name="sub", type="NS", value="ns1.sub.net"), sub_cname) is False
    assert dns_cli.has_conflict(DnsRecord(name="sub", type="A", value="1.2.3.4"), sub_cname) is True


def test_cloudflare_raises_runtime_error_not_type_error():
    ops = CloudflareDnsOps.__new__(CloudflareDnsOps)
    ops.cf = MagicMock()
    ops.cf.zones.get.return_value = []
    with pytest.raises(RuntimeError, match="zone not found"):
        ops._get_zone_id("example.com")

    ops.cf.zones.get.return_value = [{"id": "z1"}]
    ops.cf.zones.dns_records.get.return_value = []
    with pytest.raises(RuntimeError, match="record not exist"):
        ops.update_domain_record("example.com", CloudflareDnsRecord(name="www", type="A", value="1.2.3.4"))
    with pytest.raises(RuntimeError, match="delete failed"):
        ops.delete_domain_record("example.com", CloudflareDnsRecord(name="www", type="A", value="1.2.3.4"))


def test_aliyun_default_args_exact_rr_filter_and_update_ttl_line():
    ops = AliyunDnsOps.__new__(AliyunDnsOps)
    ops.clt = MagicMock()
    ops.clt.do_action_with_exception.return_value = (
        '{"TotalCount": 2, "PageNumber": 1, "PageSize": 20, "DomainRecords": {"Record": ['
        '{"RecordId": "1", "RR": "blog", "Type": "A", "Value": "1.1.1.1", "TTL": 600, "Line": "oversea"},'
        '{"RecordId": "2", "RR": "blog2", "Type": "A", "Value": "2.2.2.2", "TTL": 600, "Line": "default"}'
        ']}}'
    )

    # Calling with 1 arg works (previously raised TypeError)
    all_recs = ops.get_domain_records("example.com")
    assert len(all_recs) == 2
    assert all_recs[0].line == "oversea"

    # Filtering by rr='blog' excludes 'blog2' (Aliyun RRKeyWord substring match)
    filtered = ops.get_domain_records("example.com", rr="blog", record_type="a")
    assert [r.name for r in filtered] == ["blog"]

    # update_domain_record passes TTL and Line
    ops.clt.do_action_with_exception.return_value = '{"RecordId": "1"}'
    ops.update_domain_record(
        "example.com", DnsRecord(id="1", name="blog", type="A", value="1.1.1.1", ttl=900, line="oversea")
    )
    req = ops.clt.do_action_with_exception.call_args.args[0]
    params = req.get_query_params()
    assert params["RecordId"] == "1"
    assert params["TTL"] == 900
    assert params["Line"] == "oversea"


def test_update_cli_preserves_remote_id_and_line(tmp_path, monkeypatch):
    cfg = tmp_path / "dns.yml"
    cfg.write_text(
        """
clients:
  aliyun:
    id: k
    secret: s
dns:
  - domain: example.com
    vendor: aliyun
    records:
      - rr: www
        type: a
        value: 1.2.3.4
        ttl: 900
""",
        encoding="utf-8",
    )
    fake_client = MagicMock()
    fake_client.get_domain_records.return_value = [
        DnsRecord(id="rec-42", name="www", type="A", value="1.2.3.4", ttl=600, line="oversea")
    ]
    monkeypatch.setattr(
        dns_cli,
        "build_dns_clients",
        lambda _conf: {"aliyun": SimpleNamespace(client=fake_client, record_parser=dns_cli.default_record_parser)},
    )

    dns_cli.load_and_update_dns_config(str(cfg))
    fake_client.update_domain_record.assert_called_once()
    updated_rec = fake_client.update_domain_record.call_args.args[1]
    assert updated_rec.id == "rec-42"
    assert updated_rec.line == "oversea"
    assert updated_rec.type == "A"
    assert updated_rec.ttl == 900


def test_namecheap_string_ttl_normalization_and_no_none_mxpref():
    remote = NamecheapDnsOps._convert_to_dns_record(
        {"HostId": "1", "Name": "www", "Type": "A", "Address": "1.2.3.4", "TTL": "300", "MXPref": "10"}
    )
    desired = NamecheapDnsRecord(name="www", type="a", value="1.2.3.4", ttl=300)
    assert remote.ttl == 300
    assert remote.matches(desired) is True

    ops = NamecheapDnsOps.__new__(NamecheapDnsOps)
    ops.api = MagicMock()
    ops.add_domain_record("example.com", desired)
    add_payload = ops.api.domains_dns_addHost.call_args.args[1]
    assert "MXPref" not in add_payload
    assert add_payload == {"RecordType": "A", "HostName": "www", "Address": "1.2.3.4", "TTL": "300"}

    # update_domain_record normalizes Name/Type -> HostName/RecordType for setHosts and omits None MXPref
    ops.api.domains_dns_getHosts.return_value = [
        {"HostId": "1", "Name": "@", "Type": "URL301", "Address": "https://example.org", "TTL": "1800"},
        {"HostId": "2", "Name": "www", "Type": "A", "Address": "1.2.3.4", "TTL": "600"},
    ]
    ops.update_domain_record("example.com", desired)
    set_payload = ops.api.domains_dns_setHosts.call_args.args[1]
    assert set_payload[0]["HostName"] == "@"
    assert set_payload[0]["RecordType"] == "URL301"
    assert "Name" not in set_payload[0] and "Type" not in set_payload[0]
    assert set_payload[1] == {"RecordType": "A", "HostName": "www", "Address": "1.2.3.4", "TTL": "300"}


def test_sample_config_builds_clients_without_warning_and_unknown_cmd_exits_nonzero(monkeypatch):
    import pathlib
    import warnings

    sample_path = pathlib.Path(__file__).resolve().parents[1] / "conf" / "dns_sample.yml"
    cfg = dns_cli.load_namecheap_conf(str(sample_path))
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", PendingDeprecationWarning)
        clients = dns_cli.build_dns_clients(cfg)
    assert set(clients.keys()) == {"aliyun", "namecheap", "cloudflare"}
    assert not [w for w in caught if issubclass(w.category, PendingDeprecationWarning)]

    monkeypatch.setattr("sys.argv", ["dns-manager", "bogus", str(sample_path)])
    with pytest.raises(SystemExit) as exc_info:
        dns_cli.main()
    assert exc_info.value.code == 1
