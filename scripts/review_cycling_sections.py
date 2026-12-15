#!/usr/bin/env python3
"""Read existing private backup streams and save current-ride section evidence.

No collection, warehouse writes, model calls or notifications. Indoor rides and
short rides are included. FTP is an explicit caller-selected anchor.
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from scripts import cycling_sections
from scripts.review_pacing import backup_metadata, stream_points


def from_backup(root, target_id, ftp_anchor=None):
    root=Path(root)
    metas,excluded=backup_metadata(root)
    target=next((m for m in metas if m['activity_id']==str(target_id)),None)
    if target is None:
        raise ValueError('Target is not an available canonical cycling activity')
    paths=list((root/'lakehouse/raw/streams').glob('*_'+str(target_id)+'.json.gz'))
    if len(paths)>1:
        raise ValueError('Ambiguous stream files for target activity')
    points=[]
    if paths:
        with gzip.open(paths[0],'rt') as handle:
            stream=json.load(handle)
        if str(stream.get('activity_id'))!=str(target_id):
            raise ValueError('Stream activity identity does not match target')
        points=stream_points(stream)
    return {'activity_id':target['activity_id'], 'activity_date':target['date'],
            'source':{'kind':'existing_local_backup','stream_available':bool(paths),
                      'excluded_duplicate_count':len(excluded)},
            'cycling_sections':cycling_sections.summarize(target,points,ftp_anchor)}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',required=True,type=Path,help='Private training-companion backup root')
    parser.add_argument('--target-id',required=True,type=int)
    parser.add_argument('--ftp',type=float,help='Explicit reference watts; never written to the FTP log')
    parser.add_argument('--ftp-date',help='Effective date of the selected reference, YYYY-MM-DD')
    parser.add_argument('--ftp-source',choices=('user_log','manual'),default='manual')
    parser.add_argument('--out',required=True,type=Path,help='New private JSON file outside the public repository')
    args=parser.parse_args(argv)
    repo=Path(__file__).resolve().parents[1]
    if args.out.resolve().is_relative_to(repo):
        parser.error('Save personal evidence outside the public code repository')
    if args.ftp is None and args.ftp_date is not None:
        parser.error('--ftp-date requires --ftp')
    anchor=({'watts':args.ftp,'effective_date':args.ftp_date,'source':args.ftp_source}
            if args.ftp is not None else None)
    try:
        result=from_backup(args.root,args.target_id,anchor)
        raw=json.dumps(result,ensure_ascii=False,allow_nan=False,indent=2)+'\n'
        fd=os.open(args.out,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'w') as handle:handle.write(raw)
    except (OSError,ValueError) as exc:
        parser.exit(2,f'{exc}\n')
    print('Saved private cycling section evidence; no model or notification calls.')
    return 0


if __name__=='__main__':raise SystemExit(main())
