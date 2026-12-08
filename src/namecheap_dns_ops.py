#!/usr/bin/env python
# coding=utf-8

from namecheap import Api
from .model import NamecheapDnsRecord
from typing import List
from .utils import log_api_call, remove_suffix


class NamecheapDnsOps:
    def __init__(self, api_key, username, ip_address, sandbox, debug):
        self.api = Api(username, api_key, username, ip_address, sandbox=sandbox, debug=debug)

    @log_api_call
    def get_domain_records(self, domain: str) -> List[NamecheapDnsRecord]:
        records = self.api.domains_dns_getHosts(domain)
        return [self._convert_to_dns_record(record) for record in records]

    @staticmethod
    def _convert_to_dns_record(dict_record: dict) -> NamecheapDnsRecord:
        return NamecheapDnsRecord(
            id=dict_record['HostId'],
            name=dict_record['Name'],
            type=dict_record['Type'],
            value=dict_record['Address'],
            ttl=dict_record['TTL'],
            mx_pref=dict_record.get('MXPref', None),
        )

    @staticmethod
    def _build_host_payload(record: NamecheapDnsRecord) -> dict:
        rec_type = (record.type or '').upper()
        data = {
            'RecordType': rec_type,
            'HostName': record.name,
            'Address': record.value,
        }
        if rec_type in ('MX', 'MXE') and record.mx_pref is not None:
            data['MXPref'] = str(record.mx_pref)
        if record.ttl is not None:
            data['TTL'] = str(record.ttl)
        return data

    @staticmethod
    def _normalize_remote_host_for_set(raw: dict) -> dict:
        rec_type = str(raw.get('RecordType', raw.get('Type', ''))).upper()
        converted = {
            'HostName': str(raw.get('HostName', raw.get('Name', ''))),
            'RecordType': rec_type,
            'Address': str(raw.get('Address', '')),
        }
        ttl = raw.get('TTL')
        if ttl is not None and str(ttl) != '':
            converted['TTL'] = str(ttl)
        mx_pref = raw.get('MXPref')
        if rec_type in ('MX', 'MXE') and mx_pref is not None and str(mx_pref) != '':
            converted['MXPref'] = str(mx_pref)
        return converted

    # https://www.namecheap.com/support/api/methods/domains-dns/set-hosts/
    @log_api_call
    def add_domain_record(self, domain: str, record: NamecheapDnsRecord):
        return self.api.domains_dns_addHost(domain, self._build_host_payload(record))

    @log_api_call
    def update_domain_record(self, domain: str, record: NamecheapDnsRecord):
        host_records_remote = self.api.domains_dns_getHosts(domain)
        rec_type = (record.type or '').upper()

        host_records_new = []
        for r in host_records_remote:
            cond_type = r['Type'].upper() == rec_type
            cond_name = r['Name'].lower() == (record.name or '').lower()
            if rec_type == 'CNAME':
                cond_addr = (
                    remove_suffix(r['Address'], '.').lower()
                    == remove_suffix(record.value or '', '.').lower()
                )
            else:
                cond_addr = r['Address'] == record.value

            if cond_type and cond_name and cond_addr:
                # skipping this record as it is the one we want to replace
                pass
            else:
                host_records_new.append(self._normalize_remote_host_for_set(r))

        host_records_new.append(self._build_host_payload(record))
        return self.api.domains_dns_setHosts(domain, host_records_new)

    @log_api_call
    def delete_domain_record(self, domain, record: NamecheapDnsRecord):
        data = {
            'RecordType': record.type,
            'HostName': record.name,
            'Address': record.value
        }
        return self.api.domains_dns_delHost(domain, data)


def build_namecheap_dns_client_from_config(namecheap_conf: dict) -> NamecheapDnsOps:
    api_key = namecheap_conf.get('api_key')
    username = namecheap_conf.get('username')
    ip = namecheap_conf.get('ip')
    sandbox = namecheap_conf.get('sandbox')
    debug = namecheap_conf.get('debug')
    return NamecheapDnsOps(api_key, username, ip, sandbox, debug)
