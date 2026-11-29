import json
import os
import urllib.request
from google.ads.googleads.client import GoogleAdsClient

CUSTOMER_ID = os.getenv('GOOGLE_ADS_CUSTOMER_ID', '8754671480').replace('-', '').strip()
CAMPAIGN_ID = os.getenv('GOOGLE_ADS_CAMPAIGN_ID', '24538258041').strip()
FRAUD_LOG_URL = os.getenv(
    'FRAUD_LOG_URL',
    'https://gebzecekici.tr/.netlify/functions/fraud-log?token=gck_9f8e7d6c5b4a3210_gebze2026',
)


MAX_IP_BLOCKS = 500


def normalize_ip(ip: str) -> str:
    return ip.strip().split('/')[0]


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
    req = urllib.request.Request(FRAUD_LOG_URL, headers={'User-Agent': 'GebzeAdsGuard/2.0'})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode('utf-8'))

    raw_flagged_ips = data.get('flaggedIps', [])
    print(f"Takip edilen IP: {data.get('totalTracked', 0)} | Supheli IP: {len(raw_flagged_ips)}")
    if not raw_flagged_ips:
        print('Banlanacak yeni supheli IP yok.')
        return

    # Deduplicate flagged IPs while preserving order
    flagged_ips = []
    flagged_norm_set = set()
    for ip in raw_flagged_ips:
        norm = normalize_ip(ip)
        if norm and norm not in flagged_norm_set:
            flagged_norm_set.add(norm)
            flagged_ips.append(norm)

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
    existing_norm_ips = set()
    for r in ga.search(customer_id=CUSTOMER_ID, query=q):
        cc = r.campaign_criterion
        norm = normalize_ip(cc.ip_block.ip_address)
        existing_records.append({
            'resource_name': cc.resource_name,
            'criterion_id': int(cc.criterion_id),
            'ip': cc.ip_block.ip_address,
            'norm_ip': norm,
        })
        existing_norm_ips.add(norm)

    to_add = [ip for ip in flagged_ips if ip not in existing_norm_ips]
    print(f"Mevcut Google Ads IP engeli: {len(existing_records)}/{MAX_IP_BLOCKS} | Yeni eklenecek: {len(to_add)}")
    if not to_add:
        print('Tum supheli IP adresleri zaten engellenmis.')
        return

    # Cap to_add at MAX_IP_BLOCKS in extreme cases
    to_add = to_add[:MAX_IP_BLOCKS]

    # FIFO rotation when total exceeds Google Ads 500-IP limit
    overflow = (len(existing_records) + len(to_add)) - MAX_IP_BLOCKS
    removed_count = 0
    if overflow > 0:
        # Sort oldest first (lower criterion_id = older), prefer removing IPs no longer in active flagged list
        sorted_existing = sorted(existing_records, key=lambda x: x['criterion_id'])
        stale_old = [rec for rec in sorted_existing if rec['norm_ip'] not in flagged_norm_set]
        active_old = [rec for rec in sorted_existing if rec['norm_ip'] in flagged_norm_set]
        candidates = stale_old + active_old
        to_remove = candidates[:overflow]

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
            print(f'ROTASYON: 500 IP limiti icin en eski {removed_count} IP engeli kaldirildi.')

    create_ops = []
    for ip in to_add:
        op = client.get_type('CampaignCriterionOperation')
        cc = op.create
        cc.campaign = camp_res
        cc.negative = True
        cc.ip_block.ip_address = ip
        create_ops.append(op)

    mut_req = client.get_type('MutateCampaignCriteriaRequest')
    mut_req.customer_id = CUSTOMER_ID
    mut_req.operations.extend(create_ops)
    mut_resp = camp_crit_service.mutate_campaign_criteria(request=mut_req)
    print(f'OK: {len(mut_resp.results)} yeni supheli IP Google Ads kampanyasindan engellendi. (Rotasyon: {removed_count})')


if __name__ == '__main__':
    main()
