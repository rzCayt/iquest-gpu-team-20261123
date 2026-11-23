"""Rank GPU contest experiments by estimated point gain per minute.

JSON contract: score_mode is total_ratio or mean_capped_ratios; cap is positive.
tasks: [{id, base_points, baseline_total_us, cases:[{id, baseline_us, current_us, input_bytes,
output_bytes, family, launch_floor_us, comparable_reference_us}]}].
Nullable timing references are required fields: use null while unmeasured.
launch_floor_us records a launch reference/proxy with its own measurement scope;
it never substitutes for a measured complete-entry lower bound.
proposals: [{id, task, case, expected_us, minutes, success_probability, evidence}].
Use case_times_us: {case_id: candidate_us, ...} instead of case/expected_us
when one architecture affects multiple cases. Include measured regressions.
unscored_tasks: [id,...]. Timing units are microseconds. Proposal times and
probabilities are planning judgments. Scores computed from displayed times are
estimates; actual accepted platform points remain the authoritative result.
total_ratio requires baseline_total_us and allows unknown baseline_us=null;
mean_capped_ratios requires each baseline_us and ignores baseline_total_us.
"""
import argparse
import json
import math
from pathlib import Path


def number(value, label, *, zero=False):
    if isinstance(value, bool) or not isinstance(value, (int,float)):
        raise ValueError(f'{label}: expected finite number')
    if not math.isfinite(value) or value < 0 or (not zero and value == 0):
        raise ValueError(f'{label}: invalid number {value!r}')
    return value


def label(value, field):
    if not isinstance(value,str) or not value.strip():
        raise ValueError(f'{field}: expected nonempty string')
    return value


def proposal_times(proposal):
    if "case_times_us" in proposal:
        times = proposal["case_times_us"]
        if ("case" in proposal or "expected_us" in proposal
                or not isinstance(times, dict) or not times):
            raise ValueError(f'{proposal["id"]}: provide one nonempty case-time format')
        return times
    return {proposal["case"]: proposal["expected_us"]}


def validate(document):
    if document['score_mode'] not in ('total_ratio','mean_capped_ratios'):
        raise ValueError('unsupported score_mode')
    number(document['cap'],'cap')
    tasks={}
    for task in document['tasks']:
        key=label(task['id'],'task id')
        if key in tasks:raise ValueError(f'duplicate task {key}')
        number(task['base_points'],key+' base_points')
        if document['score_mode']=='total_ratio':
            number(task['baseline_total_us'],key+' baseline_total_us')
        if not task['cases']:raise ValueError(f'{key}: no cases')
        cases={}
        for case in task['cases']:
            cid=label(case['id'],'case id')
            if cid in cases:raise ValueError(f'{key}: duplicate case {cid}')
            if case['baseline_us'] is not None or document['score_mode']=='mean_capped_ratios':
                number(case['baseline_us'],key+'/'+cid+'/baseline_us')
            for field in ('current_us','input_bytes'):
                number(case[field],key+'/'+cid+'/'+field)
            number(case['output_bytes'],cid+' output_bytes',zero=True)
            label(case['family'],cid+' family')
            for field in ('launch_floor_us','comparable_reference_us'):
                if case[field] is not None:number(case[field],cid+'/'+field,zero=field=='launch_floor_us')
            cases[cid]=case
        tasks[key]=(task,cases)
    for key in document['unscored_tasks']:
        label(key,'unscored task')
        if key in tasks:raise ValueError(f'{key}: both scored and unscored')
    if len(set(document['unscored_tasks']))!=len(document['unscored_tasks']):
        raise ValueError('duplicate unscored task')
    ids=set()
    for proposal in document['proposals']:
        pid=label(proposal['id'],'proposal id')
        if pid in ids:raise ValueError(f'duplicate proposal {pid}')
        ids.add(pid)
        if proposal['task'] not in tasks:raise ValueError(f'{pid}: unknown scored task')
        _,cases=tasks[proposal['task']]
        for case, expected in proposal_times(proposal).items():
            if case not in cases:
                raise ValueError(f'{pid}: unknown case {case}')
            number(expected, f'{pid}/{case} expected_us')
        number(proposal['minutes'],pid+' minutes')
        number(proposal['success_probability'],pid+' success_probability',zero=True)
        if proposal['success_probability']>1:raise ValueError(f'{pid}: probability > 1')
        label(proposal['evidence'],pid+' evidence')
    return tasks


def points(task,mode,cap,case_id=None,expected_us=None,*,case_times=None):
    cases=task['cases']
    replacements = case_times if case_times is not None else {case_id: expected_us}
    times = [replacements.get(case['id'], case['current_us']) for case in cases]
    if mode=='total_ratio':
        ratio=min(cap,task['baseline_total_us']/sum(times))
    else:
        ratio=sum(min(cap,case['baseline_us']/time) for case,time in zip(cases,times))/len(cases)
    return task['base_points']*ratio


def plan(document):
    tasks=validate(document)
    mode,cap=document['score_mode'],document['cap']
    profiles=[]
    task_scores=[]
    for key,(task,cases) in tasks.items():
        total=sum(case['current_us'] for case in cases.values())
        task_score = points(task,mode,cap)
        task_scores.append({"task": key, "current_us": total, "estimated_points": task_score,
                            "remaining_points": task['base_points']*cap-task_score,
                            "total_cap_time_us": task['baseline_total_us']/cap if mode=='total_ratio' else None})
        for cid,case in cases.items():
            time=case['current_us'];mib=case['input_bytes']/2**20
            launch,reference=case['launch_floor_us'],case['comparable_reference_us']
            profile={'task':key,'case':cid,'family':case['family'],'current_us':time,
                'input_mib':mib,'us_per_input_mib':time/mib,
                'nominal_input_gb_s':case['input_bytes']/time/1000,
                'nominal_io_gb_s':(case['input_bytes']+case['output_bytes'])/time/1000,
                'share_of_task_time':time/total,'launch_floor_us':launch,
                'launch_fraction_reference':None if launch is None else launch/time,
                'screening_us_per_mib_after_launch_proxy':None if launch is None or launch>=time else (time-launch)/mib,
                'comparable_reference_us':reference,
                'slowdown_vs_comparable_reference':None if reference is None else time/reference,
                'excess_vs_comparable_reference_us':None if reference is None else time-reference}
            if mode=='mean_capped_ratios':
                cap_time = case['baseline_us']/cap
                base_case = task['base_points']/len(cases)
                awarded = base_case*min(cap,case['baseline_us']/time)
                profile.update(cap_time_us=cap_time, cap_reached=time<=cap_time,
                               time_to_cap_us=max(0,time-cap_time),
                               estimated_case_points=awarded,
                               remaining_case_points=base_case*cap-awarded)
            profiles.append(profile)
    priorities=[]
    for proposal in document['proposals']:
        task,cases=tasks[proposal['task']]
        before=points(task,mode,cap)
        replacements=proposal_times(proposal)
        after=points(task,mode,cap,case_times=replacements)
        delta=after-before
        before_times={case:cases[case]['current_us'] for case in replacements}
        priorities.append({**proposal,'current_case_times_us':before_times,
            **({'current_us': before_times[proposal['case']]} if 'case' in proposal else {}),
            'estimated_task_points_before':before,'estimated_task_points_after':after,
            'estimated_point_gain':delta,'judgment_weighted_points_per_minute':
                delta*proposal['success_probability']/proposal['minutes']})
    priorities.sort(key=lambda item:item['judgment_weighted_points_per_minute'],reverse=True)
    return {'scope':'planning estimates, not actual platform scores; nominal bytes, not DRAM counters',
        'score_mode':mode,'cap':cap,'unscored_tasks_first':document['unscored_tasks'],
        'task_scores':task_scores,'profiles':profiles,'proposal_priority':priorities}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input',type=Path);parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    result=plan(json.loads(args.input.read_text(encoding='utf-8')))
    text=json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False)+'\n'
    if args.output:args.output.write_text(text,encoding='utf-8')
    else:print(text,end='')


if __name__=='__main__':main()
