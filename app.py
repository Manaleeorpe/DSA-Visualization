from flask import Flask, render_template, request, jsonify
import sys
from collections import deque as _deque

app = Flask(__name__)


def _serialize(v, depth=0):
    """Recursively convert a Python value to a JSON-serializable snapshot."""
    if depth > 6:
        return None
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, str):
        return v

    if isinstance(v, _deque):
        items = list(v)
        if len(items) <= 100 and all(isinstance(e, (int, float, str)) for e in items):
            return {'__type__': 'queue', 'data': items}
        return None

    if isinstance(v, (list, tuple)):
        if len(v) == 0:
            return []
        # 2D array: list of lists
        if all(isinstance(row, (list, tuple)) for row in v) and len(v) <= 30:
            rows = []
            ok = True
            for row in v:
                if len(row) > 50 or not all(isinstance(e, (int, float, str)) for e in row):
                    ok = False
                    break
                rows.append(list(row))
            if ok:
                return {'__type__': '2d', 'data': rows}
        # 1D array of primitives
        if len(v) <= 100 and all(isinstance(e, (int, float, str)) for e in v):
            return list(v)
        # List of node objects (e.g. stack of TreeNodes) — extract .val
        if len(v) <= 100 and all(hasattr(e, 'val') and isinstance(getattr(e, 'val', None), (int, float, str)) for e in v):
            return [e.val for e in v]
        return None

    if isinstance(v, set):
        if len(v) <= 100 and all(isinstance(e, (int, float, str)) for e in v):
            try:
                items = sorted(list(v))
            except TypeError:
                items = sorted([str(e) for e in v])
            return {'__type__': 'set', 'data': items}
        return None

    if isinstance(v, dict):
        if len(v) > 100:
            return None
        simplified = {}
        for dk, dv in list(v.items())[:50]:
            if not isinstance(dk, (int, float, str)):
                continue
            sv = _serialize(dv, depth + 1)
            if sv is not None:
                simplified[str(dk)] = sv
        return {'__type__': 'dict', 'data': simplified}

    if hasattr(v, '__dict__'):
        attrs = v.__dict__
        # Linked list node: has val + next
        if 'val' in attrs and 'next' in attrs:
            nodes = []
            curr = v
            visited = set()
            while curr is not None and id(curr) not in visited and len(nodes) < 50:
                visited.add(id(curr))
                val = getattr(curr, 'val', '?')
                nodes.append(val if isinstance(val, (int, float, str)) else str(val))
                curr = getattr(curr, 'next', None)
            return {'__type__': 'linked_list', 'data': nodes}
        # Binary tree node: has val + left/right
        if 'val' in attrs and ('left' in attrs or 'right' in attrs):
            def _ser_tree(node, d=0):
                if node is None or d > 7:
                    return None
                val = getattr(node, 'val', '?')
                if not isinstance(val, (int, float, str)):
                    val = str(val)
                return {
                    'val': val,
                    'left':  _ser_tree(getattr(node, 'left',  None), d + 1),
                    'right': _ser_tree(getattr(node, 'right', None), d + 1),
                }
            return {'__type__': 'tree', 'data': _ser_tree(v)}

    return None


def trace_code(code):
    steps = []
    lines = code.split('\n')
    step_count = [0]
    MAX_STEPS = 1000

    def local_tracer(frame, event, arg):
        if step_count[0] >= MAX_STEPS:
            raise RuntimeError(f"Stopped: exceeded {MAX_STEPS} steps (possible infinite loop)")

        if event == 'line' or (event == 'return' and frame.f_code.co_name == '<module>'):
            step_count[0] += 1
            snapshot = {}
            for k, v in frame.f_locals.items():
                if k.startswith('_'):
                    continue
                try:
                    sv = _serialize(v)
                    if sv is not None:
                        snapshot[k] = sv
                except Exception:
                    pass

            line_idx = frame.f_lineno - 1
            steps.append({
                'line': frame.f_lineno,
                'line_text': lines[line_idx].rstrip() if 0 <= line_idx < len(lines) else '',
                'vars': snapshot,
            })
        return local_tracer

    def global_tracer(frame, event, arg):
        if event == 'call' and frame.f_code.co_filename == '<string>':
            name = frame.f_code.co_name
            # Skip dunder methods (__init__, __repr__, etc.) — tracing inside them
            # causes the caller's variables to vanish from scope, which makes
            # persistent visualizations flicker (container gets destroyed & recreated).
            if name.startswith('__') and name.endswith('__'):
                return None
            return local_tracer
        return None

    import builtins as _builtins
    safe_builtins = {
        'range': range, 'len': len, 'print': lambda *a, **k: None,
        'int': int, 'float': float, 'str': str,
        'list': list, 'tuple': tuple, 'dict': dict, 'set': set,
        'enumerate': enumerate, 'zip': zip, 'sum': sum,
        'max': max, 'min': min, 'abs': abs,
        'sorted': sorted, 'reversed': reversed,
        'isinstance': isinstance, 'hasattr': hasattr, 'getattr': getattr,
        'True': True, 'False': False, 'None': None,
        'deque': _deque,
        '__build_class__': _builtins.__build_class__,
        '__name__': '__main__',
    }

    old_trace = sys.gettrace()
    sys.settrace(global_tracer)
    error = None

    try:
        exec(compile(code, '<string>', 'exec'), {'__builtins__': safe_builtins})
    except RuntimeError as e:
        error = str(e)
    except Exception as e:
        error = f"{type(e).__name__}: {e}"
    finally:
        sys.settrace(old_trace)

    return {'steps': steps, 'error': error, 'lines': lines}


@app.route('/')
def index():
    return render_template('index.html')


@app.route('/trace2', methods=['POST'])
def trace2():
    data = request.get_json(force=True)
    build    = data.get('build', '').strip()
    traverse = data.get('traverse', '').strip()
    combined = '\n'.join(filter(None, [build, traverse]))
    if not combined:
        return jsonify({'steps': [], 'error': 'No code', 'build_line_count': 0, 'lines': []})
    build_line_count = len(build.split('\n')) if build else 0
    result = trace_code(combined)
    result['build_line_count'] = build_line_count
    return jsonify(result)


@app.route('/trace', methods=['POST'])
def trace():
    data = request.get_json(force=True)
    code = data.get('code', '').strip()
    if not code:
        return jsonify({'steps': [], 'error': 'No code provided', 'lines': []})
    return jsonify(trace_code(code))


if __name__ == '__main__':
    import os
    port = int(os.environ.get('PORT', 5000))
    print(f"DSA Visualizer running at http://localhost:{port}")
    app.run(host='0.0.0.0', port=port, debug=False)
