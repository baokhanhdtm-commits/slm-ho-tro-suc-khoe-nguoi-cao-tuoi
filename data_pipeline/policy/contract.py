"""T4-01 data contract. Validation only; this module does not diagnose or assign risk.

The T4-06 subscriber_contract adapter uses this contract. The older MQTT demo
retains its historical behavior and is not the T4-06 baseline entry point.
Measurement status is supplied by the caller from documented provenance, never
inferred from a physiological number or from the model's confidence.
"""
from pathlib import Path
import json
import math

POLICY_PATH=Path(__file__).with_name('policy_v1.json')

def load_policy():
    return json.loads(POLICY_PATH.read_text(encoding='utf8'))

def numeric_errors(field,value):
    if value is None:return []
    if isinstance(value,bool) or not isinstance(value,(int,float)):
        return [f'{field}: expected a number or null; boolean/string is invalid']
    if not math.isfinite(value):return [f'{field}: non-finite number']
    if value<=0:return [f'{field}: zero/negative is not a usable measured value']
    if field=='spo2_percent' and value>100:return [f'{field}: percentage exceeds 100']
    return []

def canonical_measurement(field,value=None,status='not_provided'):
    """Return value, provenance, errors; no imputation, default zero, or risk label."""
    policy=load_policy()
    if field not in policy['sensor_fields']:raise ValueError('Unknown sensor field')
    if status not in policy['measurement_statuses']:raise ValueError('Unknown measurement status')
    raw_text=repr(value)
    result={'status':status,'raw_value_text':raw_text,'usable_current_value':None}
    errors=[]
    if status=='current':
        errors=numeric_errors(field,value)
        if value is None:errors=[f'{field}: current status requires a value']
        if errors:result['status']='invalid'
        else:result['usable_current_value']=value
    # Non-current or unreliable raw values are retained in provenance only.
    return result['usable_current_value'],result,errors

def build_input(speech_text,age_group,activity_context,measurements=None):
    measurements=measurements or {}
    payload={'speech_text':speech_text,'age_group':age_group,'activity_context':activity_context}
    provenance={};errors=[]
    for field in load_policy()['sensor_fields']:
        item=measurements.get(field,{})
        if not isinstance(item,dict):raise TypeError('Measurement must include value/status')
        value,trace,issues=canonical_measurement(field,item.get('value'),item.get('status','not_provided'))
        payload[field]=value;provenance[field]=trace;errors.extend(issues)
    errors.extend(validate_input(payload))
    return payload,provenance,errors

def validate_input(payload):
    p=load_policy();errors=[]
    if not isinstance(payload,dict):return ['input must be an object']
    if set(payload)!=set(p['input_fields']):errors.append('input keys must be exactly the five model inputs')
    speech=payload.get('speech_text')
    if not isinstance(speech,str) or not speech.strip():
        errors.append('no usable transcript: do not fabricate speech; handle outside the speech-model path')
    if payload.get('age_group') not in p['age_groups']:errors.append('invalid age_group')
    if payload.get('activity_context') not in p['activity_contexts']:errors.append('invalid activity_context')
    for field in p['sensor_fields']:errors.extend(numeric_errors(field,payload.get(field)))
    return errors

def dialogue_action(risk_level,clarification_rounds=0,can_clarify=True,urgent_context=False):
    """Operational action, kept outside the six target fields. No automatic diagnosis."""
    p=load_policy()
    if risk_level not in p['risk_levels']:raise ValueError('Invalid risk level')
    if isinstance(clarification_rounds,bool) or not isinstance(clarification_rounds,int) or clarification_rounds<0:
        raise ValueError('clarification_rounds must be a nonnegative integer')
    if risk_level=='CRITICAL':return 'emergency_now'
    if risk_level=='HIGH' or urgent_context:return 'urgent_contact'
    if risk_level=='MEDIUM':return 'planned_assessment'
    if risk_level=='LOW':return 'routine_monitoring'
    if not can_clarify or clarification_rounds>=p['dialogue']['max_focused_clarifications']:
        return 'handoff_unresolved'
    return 'clarify'

def validate_target(target,action=None):
    p=load_policy();errors=[]
    if not isinstance(target,dict):return ['target must be an object']
    if set(target)!=set(p['target_fields']):errors.append('target keys must be exactly the six output fields')
    if target.get('intent') not in p['intents']:errors.append('invalid intent')
    if target.get('emotion') not in p['emotions']:errors.append('invalid emotion')
    if target.get('risk_level') not in p['risk_levels']:errors.append('invalid risk_level')
    for key in ['risk_reason','recommendation']:
        if not isinstance(target.get(key),str) or not target[key].strip():errors.append(f'{key}: required nonempty text')
    q=target.get('follow_up_question')
    if q is not None and (not isinstance(q,str) or not q.strip()):errors.append('follow_up_question must be nonempty text or null')
    if target.get('risk_level')=='CRITICAL' and q is not None:errors.append('CRITICAL must not wait for a follow-up question')
    if target.get('risk_level') is None and q is None and action not in ['handoff_unresolved','urgent_contact','emergency_now']:
        errors.append('null without question needs an explicit handoff/urgent action in conversation metadata')
    if action=='handoff_unresolved' and q is not None:errors.append('handoff must end clarification questions')
    return errors
