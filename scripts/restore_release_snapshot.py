"""Pin release metadata after verifying independently downloaded raw data."""
import json
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from insight_agent.data import file_hash

def main():
    frozen=ROOT/'data/mind/source.frozen.json'
    data=json.loads(frozen.read_text(encoding='utf-8'))
    if file_hash(ROOT/'data/mind/rec_daily.csv')!=data['aggregate_sha256']:raise RuntimeError('Aggregate differs from release')
    for archive in data['archives'].values():
        if file_hash(ROOT/archive['path'])!=archive['sha256']:raise RuntimeError('Downloaded archive differs from release')
    (ROOT/'data/mind/source.json').write_bytes(frozen.read_bytes())
    print('Verified data bytes; restored release provenance metadata. Current download receipts remain in data/mind/raw/*.download.json.')

if __name__=='__main__':main()
