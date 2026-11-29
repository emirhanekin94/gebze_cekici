import ipaddress
import json
import os
import urllib.request
from collections import defaultdict
from google.ads.googleads.client import GoogleAdsClient

CUSTOMER_ID = os.getenv('GOOGLE_ADS_CUSTOMER_ID', '8754671480').replace('-', '').strip()
CAMPAIGN_ID = os.getenv('GOOGLE_ADS_CAMPAIGN_ID', '24538258041').strip()
FRAUD_LOG_URL = os.getenv(
    'FRAUD_LOG_URL',
    'https://gebzecekici.tr/.netlify/functions/fraud-log?token=gck_9f8e7d6c5b4a3210_gebze2026',
)
MAX_IP_BLOCKS = 500
SUBNET_24_THRESHOLD = 3


def normalize_entry(raw: str) -> str:
    """Normalize IP or CIDR: strip /32 (IPv4) and /128 (IPv6), preserve real CIDRs like /24."""
    s = (raw or '').strip()
    if not s:
        return ''
    try:
        if '/' in s:
            net = ipaddress.ip_network(s, strict=False)
            if (net.version == 4 and net.prefixlen == 32) or (net.version == 6 and net.prefixlen == 128):
                return str(net.network_address)
            return str(net)
        addr = ipaddress.ip_address(s)
        return str(addr)
    except ValueError:
        return s.split('/')[0]


def ipv4_to_24(ip_str: str):
    """Return 'a.b.c.0/24' if ip_str is a single IPv4 address, else None."""
    try:
        if '/' in ip_str:
            return None
        addr = ipaddress.ip_address(ip_str)
        if addr.version != 4:
            return None
        return str(ipaddress.ip_network(f'{addr}/24', strict=False))
    except ValueError:
        return None


def ip_covered_by_subnets(ip_str: str, subnets) -> bool:
    try:
        if '/' in ip_str:
            return False
        addr = ipaddress.ip_address(ip_str)
        return any(addr in net for net in subnets)
    except ValueError:
        return False


def get_client():
    creds = {
        'developer_token': os.environ['GOOGLE_ADS_DEVELOPER_TOKEN'],
        'client_id': os.environ['GOOGLE_ADS_CLIENT_ID'],
        'client_secret': os.environ['GOOGLE_ADS_CLIENT_SECRET'],
        'refresh_token': os.environ['GOOGLE_ADS_REFRESH_TOKEN'],
        'use_proto_plus': True,
    }
    login_id = os.getenv('GOOGLE_ADS_LOGIN_CUSTOMER_ID', '').replace('-', '').strip()
    if login_id:
        creds['login_customer_id'] = login_id
    return GoogleAdsClient.load_from_dict(creds)


def main():
    req = urllib.request.Request(FRAUD_LOG_URL, headers={'User-Agent': 'GebzeAdsGuard/2.1'})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode('utf-8'))

    raw_flagged_ips = list(data.get('flaggedIps', []))
    recent_records = data.get('recent', []) or []
    flagged_records = data.get('flagged', []) or []

    # 1) Protect /24 subnets that have any real conversion (never subnet-ban converting neighborhoods)
    safe_subnets_24 = set()
    for rec in recent_records + flagged_records:
        if rec.get('converted') and rec.get('ip'):
            sub = ipv4_to_24(normalize_entry(rec['ip']))
            if sub:
                safe_subnets_24.add(sub)

    # 2) Also catch foreign / VPN non-converting visitors on first click from recent records
    vpn_first_click_ips = []
    for rec in recent_records:
        country = (rec.get('country') or '').strip().upper()
        if country and country != 'TR' and not rec.get('converted') and rec.get('ip'):
            vpn_first_click_ips.append(rec['ip'])

    # Deduplicate all candidate suspicious IPs while preserving order
    suspicious_ips = []
    seen = set()
    for ip in raw_flagged_ips + vpn_first_click_ips:
        norm = normalize_entry(ip)
        if norm and norm not in seen:
            seen.add(norm)
            suspicious_ips.append(norm)

    print(
        f"Takip edilen IP: {data.get('totalTracked', 0)} | "
        f"Supheli IP: {len(suspicious_ips)} (VPN ilk tik: {len(vpn_first_click_ips)})"
    )
    if not suspicious_ips:
        print('Banlanacak yeni supheli IP yok.')
        return

    # 3) Escalate /24 subnets with >= SUBNET_24_THRESHOLD distinct suspicious IPv4s and 0 conversions
    by_subnet = defaultdict(list)
    for ip in suspicious_ips:
        sub = ipv4_to_24(ip)
        if sub:
            by_subnet[sub].append(ip)

    escalated_subnets = {
        sub for sub, members in by_subnet.items()
        if len(members) >= SUBNET_24_THRESHOLD and sub not in safe_subnets_24
    }
    escalated_nets = [ipaddress.ip_network(s, strict=False) for s in escalated_subnets]

    desired_entries = []
    desired_set = set()
    for sub in sorted(escalated_subnets):
        desired_entries.append(sub)
        desired_set.add(sub)
    for ip in suspicious_ips:
        if ip_covered_by_subnets(ip, escalated_nets):
            continue
        if ip not in desired_set:
            desired_entries.append(ip)
            desired_set.add(ip)

    client = get_client()
    ga = client.get_service('GoogleAdsService')
    camp_crit_service = client.get_service('CampaignCriterionService')
    camp_res = f'customers/{CUSTOMER_ID}/campaigns/{CAMPAIGN_ID}'

    q = f"""
        SELECT
          campaign_criterion.resource_name,
          campaign_criterion.criterion_id,
          campaign_criterion.ip_block.ip_address
        FROM campaign_criterion
        WHERE campaign.id = {CAMPAIGN_ID}
          AND campaign_criterion.type = 'IP_BLOCK'
          AND campaign_criterion.status != 'REMOVED'
    """
    existing_records = []
    existing_norm_set = set()
    existing_subnet_nets = []
    for r in ga.search(customer_id=CUSTOMER_ID, query=q):
        cc = r.campaign_criterion
        norm = normalize_entry(cc.ip_block.ip_address)
        existing_records.append({
            'resource_name': cc.resource_name,
            'criterion_id': int(cc.criterion_id),
            'ip': cc.ip_block.ip_address,
            'norm': norm,
        })
        existing_norm_set.add(norm)
        if '/' in norm:
            try:
                existing_subnet_nets.append(ipaddress.ip_network(norm, strict=False))
            except ValueError:
                pass

    to_add = [
        entry for entry in desired_entries
        if entry not in existing_norm_set
        and not ip_covered_by_subnets(entry, existing_subnet_nets)
    ]

    print(
        f"Mevcut Google Ads IP engeli: {len(existing_records)}/{MAX_IP_BLOCKS} | "
        f"Yeni eklenecek: {len(to_add)} (/24 blok: {len(escalated_subnets)})"
    )
    if not to_add:
        print('Tum supheli IP ve bloklar zaten engellenmis.')
        return

    to_add = to_add[:MAX_IP_BLOCKS]

    # Collect removals:
    # (a) Redundant single IPs already covered by newly escalated /24 subnets
    new_subnet_nets = [
        ipaddress.ip_network(entry, strict=False)
        for entry in to_add
        if '/' in entry
    ]
    redundant_records = [
        rec for rec in existing_records
        if ip_covered_by_subnets(rec['norm'], new_subnet_nets)
    ]
    redundant_res = {rec['resource_name'] for rec in redundant_records}

    # (b) FIFO rotation if total still exceeds MAX_IP_BLOCKS
    remaining_existing = [rec for rec in existing_records if rec['resource_name'] not in redundant_res]
    overflow = (len(remaining_existing) + len(to_add)) - MAX_IP_BLOCKS
    fifo_remove = []
    if overflow > 0:
        sorted_existing = sorted(remaining_existing, key=lambda x: x['criterion_id'])
        stale_old = [rec for rec in sorted_existing if rec['norm'] not in desired_set]
        active_old = [rec for rec in sorted_existing if rec['norm'] in desired_set]
        fifo_remove = (stale_old + active_old)[:overflow]

    to_remove = redundant_records + fifo_remove
    removed_count = 0
    if to_remove:
        remove_ops = []
        for rec in to_remove:
            op = client.get_type('CampaignCriterionOperation')
            op.remove = rec['resource_name']
            remove_ops.append(op)
        rem_req = client.get_type('MutateCampaignCriteriaRequest')
        rem_req.customer_id = CUSTOMER_ID
        rem_req.operations.extend(remove_ops)
        rem_resp = camp_crit_service.mutate_campaign_criteria(request=rem_req)
        removed_count = len(rem_resp.results)
        print(
            f"TEMIZLIK/ROTASYON: {removed_count} eski/kapsanan IP engeli kaldirildi "
            f"(kapsanan /32: {len(redundant_records)}, FIFO: {len(fifo_remove)})."
        )

    create_ops = []
    for entry in to_add:
        op = client.get_type('CampaignCriterionOperation')
        cc = op.create
        cc.campaign = camp_res
        cc.negative = True
        cc.ip_block.ip_address = entry
        create_ops.append(op)

    mut_req = client.get_type('MutateCampaignCriteriaRequest')
    mut_req.customer_id = CUSTOMER_ID
    mut_req.operations.extend(create_ops)
    mut_resp = camp_crit_service.mutate_campaign_criteria(request=mut_req)
    print(
        f"OK: {len(mut_resp.results)} yeni supheli IP/blok Google Ads kampanyasindan engellendi. "
        f"(Kaldirilan: {removed_count})"
    )


if __name__ == '__main__':
    main()
