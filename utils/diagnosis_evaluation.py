"""Knowledge-point evaluation against independent teacher/test labels."""
import math


def evaluate_weak_labels(estimates, reference, threshold=0.4):
    tp = fp = fn = tn = missing = 0
    errors = []
    student_results = []
    for sid, values in reference.items():
        predicted = estimates.get(sid, estimates.get(str(sid), {}))
        matched = correct = 0
        for kp, truth in values.items():
            score = predicted.get(kp, predicted.get(str(kp)))
            if score is None or not math.isfinite(float(score)):
                missing += 1
                continue
            truth, score = float(truth), float(score)
            if not (0 <= truth <= 1 and 0 <= score <= 1):
                raise ValueError('Reference and estimated scores must be within 0..1')
            actual, estimated = truth < threshold, score < threshold
            tp += actual and estimated
            fp += not actual and estimated
            fn += actual and not estimated
            tn += not actual and not estimated
            matched += 1
            correct += actual == estimated
            errors.append(abs(score - truth))
        student_results.append({'student_id': str(sid), 'matched': matched,
                                'match_rate': correct / matched if matched else None})
    total = tp + fp + fn + tn
    return {'reference_pairs': total + missing, 'evaluated_pairs': total,
            'coverage': total / (total + missing) if total + missing else 0.0,
            'missing_pairs': missing, 'tp': tp, 'fp': fp, 'fn': fn, 'tn': tn,
            'precision': tp / (tp + fp) if tp + fp else None,
            'recall': tp / (tp + fn) if tp + fn else None,
            'f1': 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None,
            'match_rate': (tp + tn) / total if total else None,
            'mean_absolute_error': sum(errors) / total if total else None,
            'students': student_results, 'weak_threshold': threshold,
            'interpretation': 'Independent knowledge-point labels; answer prediction is reported separately'}
