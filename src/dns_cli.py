#!/usr/bin/env python
# coding=utf-8

from __future__ import print_function
from typing import Callable, Mapping, List

import sys
import yaml
from .namecheap_dns_ops import build_namecheap_dns_client_from_config
from .aliyun_dns_ops import build_aliyun_dns_client_from_config
from .cloudflare_dns_ops import build_cloudflare_dns_client_from_config
from .model import *
from .utils import remove_suffix


class DnsProvider:
    client = any
    record_parser = Callable[[dict], List[DnsRecord]]

    def __init__(self, client: any,
                 record_parser: Callable[[dict], List[DnsRecord]] = parse_dns_record_from_config):
        self.client = client
        self.record_parser = record_parser


client_factories = {
    'namecheap': build_namecheap_dns_client_from_config,
    'aliyun': build_aliyun_dns_client_from_config,
    'cloudflare': build_cloudflare_dns_client_from_config,
}

default_record_parser = parse_dns_record_from_config
record_parsers = {
    'namecheap': parse_namecheap_dns_record_from_config,
    'cloudflare': parse_cloudflare_dns_record_from_config,
}


def load_namecheap_conf(path):
    with open(path) as fp:
        return yaml.safe_load(fp)


def build_dns_clients(clients_conf) -> Mapping[str, DnsProvider]:
    clients_conf = clients_conf.get(CFG_KEY_CLIENTS)
    clients = {}
    for vendor, factory in client_factories.items():
        client_conf = clients_conf.get(vendor)
        if client_conf is not None:
            record_parser = record_parsers.get(vendor, default_record_parser)
            clients[vendor] = DnsProvider(client=factory(client_conf), record_parser=record_parser)
    return clients


def load_and_update_dns_config(cfg_path):
    dns_conf = load_namecheap_conf(cfg_path)
    clients = build_dns_clients(dns_conf)

    for config in dns_conf.get(CFG_KEY_DNS):
        domain = config.get(CFG_KEY_DNS_DOMAIN)
        client = clients[config.get(CFG_KEY_DNS_VENDOR)]

        online_records = client.client.get_domain_records(domain)
        for r in config.get(CFG_KEY_DNS_RECORDS):
            records = client.record_parser(r)
            values = [r.value for r in records]
            reserve_set = values.copy()

            # create record if not exists
            for record in records:
                matches_records = _find_matches_records(online_records, record.name, record.type)
                same_name_records = _find_matches_records(online_records, record.name)

                value_match_record = next(
                    (r for r in matches_records if _is_record_value_match_any(r, record.type, record.value)), None)

                if value_match_record is None:  # value not exist, create it
                    for same_name_record in same_name_records:  # resolve conflict record first
                        if has_conflict(same_name_record, record):
                            print('try delete old record due to conflict {}'
                                  .format(same_name_record.sprint_with_domain(domain)))
                            client.client.delete_domain_record(domain, same_name_record)
                            if record.type == same_name_record.type:
                                reserve_set.append(same_name_record.value)
                    print('try add record {}'.format(record.sprint_with_domain(domain)))
                    print(client.client.add_domain_record(domain, record))
                elif not value_match_record.matches(record):
                    # Preserve remote record id (and provider metadata like Aliyun line / Cloudflare zone_id) on update.
                    if record.id is None:
                        record.id = value_match_record.id
                    if record.line is None:
                        record.line = value_match_record.line
                    if isinstance(record, CloudflareDnsRecord) and isinstance(value_match_record, CloudflareDnsRecord):
                        if record.zone_id is None:
                            record.zone_id = value_match_record.zone_id
                    print('try update record {} => {}'.format(value_match_record.sprint_with_domain(domain),
                                                              record.sprint_with_domain(domain)))
                    print(client.client.update_domain_record(domain, record))

                print('status now {}'.format(record.sprint_with_domain(domain)))

            # delete record which record's value not present at config file
            for record in records:
                matches_records = _find_matches_records(online_records, record.name, record.type)
                if any(not _is_record_value_match_any(r, record.type, values) for r in matches_records):
                    # delete records no longer needed
                    for matches_record in matches_records:
                        if matches_record.value not in reserve_set:
                            print('try delete old record {}'.format(matches_record.sprint_with_domain(domain)))
                            client.client.delete_domain_record(domain, matches_record)
                    online_records = client.client.get_domain_records(domain)

    print('Done.')


def show_online_config(cfg_path):
    namecheap_conf = load_namecheap_conf(cfg_path)
    clients = build_dns_clients(namecheap_conf)

    for config in namecheap_conf.get(CFG_KEY_DNS):
        domain = config.get(CFG_KEY_DNS_DOMAIN)
        client = clients[config.get(CFG_KEY_DNS_VENDOR)]
        online_records = client.client.get_domain_records(domain)

        for r in config.get(CFG_KEY_DNS_RECORDS):
            record = client.record_parser(r)
            _print_matches_records(online_records, domain, record[0].name, record[0].type)

    print('End.')


def _print_matches_records(records, domain, rr, record_type):
    matches_records = _find_matches_records(records, rr, record_type)
    if not matches_records:
        print('status now [{}] {}.{} -> nil'.format(record_type, rr, domain))

    for record in matches_records:
        print('status now {}'.format(record.sprint_with_domain(domain)))


_PROTECTED_RECORD_TYPES = frozenset({'NS', 'SOA'})
_APEX_CNAME_CONFLICT_TYPES = frozenset({'A', 'AAAA', 'CNAME'})


def has_conflict(old_record: DnsRecord, new_record: DnsRecord) -> bool:
    old_type = (old_record.type or '').upper()
    new_type = (new_record.type or '').upper()
    if old_type in _PROTECTED_RECORD_TYPES:
        return False
    if (old_record.name or '').lower() == '@':
        if new_type == 'CNAME':
            return old_type in _APEX_CNAME_CONFLICT_TYPES
        if old_type == 'CNAME':
            return new_type in _APEX_CNAME_CONFLICT_TYPES
        return False
    if new_type == 'CNAME':
        return old_type in ['CNAME', 'A', 'AAAA']
    elif new_type in ['A', 'AAAA']:
        return old_type == 'CNAME'
    return new_type == old_type and new_record.value == old_record.value


def _find_matches_records(records, rr, record_type=None) -> List[DnsRecord]:
    want_rr = (rr or '').lower()
    want_type = record_type.upper() if record_type is not None else None
    return [
        record for record in records
        if (record.name or '').lower() == want_rr
        and (want_type is None or (record.type or '').upper() == want_type)
    ]


def _is_record_value_match_any(record: DnsRecord, record_type: str, values):
    # Guard against passing a single string (which previously caused substring matching like '1.2.3.4' in '11.2.3.4').
    if isinstance(values, str):
        values = [values]
    if record.value in values:
        return True
    if (record_type or '').upper() == 'CNAME':
        rec_val = remove_suffix(record.value, '.').lower()
        return any(rec_val == remove_suffix(value, '.').lower() for value in values)
    return False


GUIDE_DOC = '''\
Usage:
    dns-manager <command> [/path/to/dns/config]

Commands:
    status    show current dns status
    update    load dns config from local, flush local config to name server
'''


def main():
    params = sys.argv[1:]

    if len(params) < 2:
        print(GUIDE_DOC)
        return

    command = params[0]
    cfg_path = params[1]

    if command == 'update':
        load_and_update_dns_config(cfg_path)
    elif command == 'status':
        show_online_config(cfg_path)
    else:
        print('unknown command', command, file=sys.stderr)
        sys.exit(1)


if __name__ == '__main__':
    main()
