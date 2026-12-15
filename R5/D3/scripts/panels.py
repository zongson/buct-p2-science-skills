"""One numeric predictor, one or more response panels. Missing y breaks lines."""
import csv, math, json
from pathlib import Path
from collections import defaultdict
from figlib import qa as Q
from figlib.kit import PALETTE, choose_font


def panels(src, out, p, head, rows, prov, cid, contract):
    from make_figure import replay, sha256, write_json, contract_check, apply_contract_aliases
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib import font_manager

    kind = p['kind']
    x = p['x']
    ys = p.get('values') or [p['value']]
    if kind not in ('line', 'scatter') or not isinstance(ys, list) or not 1 <= len(ys) <= 4 or len(set(ys)) != len(ys):
        raise ValueError('use line or scatter with 1 to 4 distinct response columns')
    if p['scale'] != 1:
        raise ValueError('panel mode expects source units')
    group = p.get('series')
    units = p.get('units', {})

    def label(name):
        return name + (' (' + units[name] + ')' if units.get(name) else '')

    cols = [x, *ys] + ([group] if group else [])
    if set(cols) - set(head):
        raise ValueError('unknown fields: ' + repr(set(cols) - set(head)))
    series = defaultdict(list)
    dropped = []
    missing = []
    points = []

    def num(s):
        try:
            y = float(s)
            return y if math.isfinite(y) else None
        except ValueError:
            return None

    for loc, row in zip(prov['locs'], rows):
        raw = dict(zip(head, row))
        g = raw[group].strip() if group else 'All'
        xv = num(raw[x])
        if xv is None or not g:
            if kind == 'line':
                raise ValueError('cannot order line with missing x or series at ' + str(loc))
            dropped.append([loc, raw[x], g])
            continue
        series[g].append((xv, loc, raw))
    if not 1 <= len(series) <= len(PALETTE):
        raise ValueError('split into panels with 1–7 series')
    w, h, dpi = float(p['width_mm']), float(p['height_mm']), int(p['dpi'])
    if w < 85 or h < 55 * len(ys) or dpi < 72 or w * h * (dpi / 25.4) ** 2 > 40000000:
        raise ValueError('adjust panel size: width >=85 mm, height >=55 mm per panel, <=40 MP')
    fonts = {}
    for t in font_manager.fontManager.ttflist:
        fonts.setdefault(t.name, set()).add(t.weight)
    label_text = ' '.join([p.get('title') or '', x, *ys] + [str(g) for g in series]
                         + [str(units.get(k, '')) for k in units])
    chosen = choose_font(label_text, fonts, requested=p.get('font'))
    matplotlib.rcParams.update({
        'font.family': 'sans-serif',
        'font.sans-serif': ([chosen] if chosen else []) + ['DejaVu Sans'],
        'pdf.fonttype': 42, 'font.size': 9,
        'axes.spines.right': False, 'axes.spines.top': False,
    })
    fig, axs = plt.subplots(len(ys), 1, figsize=(w / 25.4, h / 25.4), layout='constrained', squeeze=False)
    for ax, y in zip(axs[:, 0], ys):
        start = len(points)
        for (g, seq), style in zip(series.items(), PALETTE):
            seq.sort(key=lambda r: r[0])
            xs = []
            vs = []
            for xv, loc, raw in seq:
                if kind == 'line' and xs and xv == xs[-1]:
                    raise ValueError('repeated x in series; specify replicate or use scatter')
                v = num(raw[y])
                xs.append(xv)
                vs.append(v if v is not None else float('nan'))
                if v is None:
                    missing.append([loc, y, raw[y]])
                    continue
                points.append([y, g, loc, raw[x], raw[y], xv, v, units.get(y, '')])
            if any(math.isfinite(v) for v in vs):
                ax.plot(xs, vs, linestyle='-' if kind == 'line' else 'none',
                        marker=style['marker'], color=style['edge'], ms=4, alpha=.8, lw=1.1, label=g)
        if start == len(points):
            raise ValueError('no valid points for ' + y)
        ax.set_xlabel(label(x))
        ax.set_ylabel(label(y))
        ax.grid(axis='y', alpha=.22)
        ax.margins(.07)
        from matplotlib.ticker import MaxNLocator, FuncFormatter
        ax.yaxis.set_major_locator(MaxNLocator(nbins=5, min_n_ticks=3))
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, pos: '%g' % v))
        if group:
            ax.legend(loc='upper left', bbox_to_anchor=(1, 1), frameon=False)
    if p.get('title'):
        fig.suptitle(p['title'])
    paths = {k: out / name for k, name in p['outputs'].items()}
    fig.savefig(paths['figure'], dpi=dpi)
    fig.savefig(paths['vector'])
    axes_meta = []
    for ax, y in zip(axs[:, 0], ys):
        pos = ax.get_position()
        axes_meta.append({
            'panel': y,
            'bbox_fig': [float(pos.x0), float(pos.y0), float(pos.width), float(pos.height)],
            'xlim': [float(v) for v in ax.get_xlim()],
            'ylim': [float(v) for v in ax.get_ylim()],
            'x_label': label(x), 'y_label': label(y),
        })
    plt.close(fig)
    with paths['marks'].open('w', encoding='utf8', newline='') as f:
        cw = csv.writer(f)
        cw.writerow(['panel', 'series', 'source_loc', 'raw_x', 'raw_y', 'x', 'y', 'unit'])
        cw.writerows(points)
    axis_summary = '; '.join([f'x = {label(x)}'] + [f'y = {label(y)}' for y in ys])
    series_note = (' Series are distinguished by colour and marker: ' + ', '.join(series) + '.') if group else ''
    caption = ('Each marker is one observed pair. '
               + ('Lines connect distinct ordered x within each series; invalid y breaks a line.' if kind == 'line'
                  else 'No trend or causal relationship is inferred.')
               + f' Axis labels and units: {axis_summary}.' + series_note
               + f' {len(points)} markers across {len(ys)} panel(s), {len(dropped)} row(s) excluded, '
               + f'{len(missing)} missing or invalid responses. Exact repeats retained. No inferential test.')
    paths['caption'].write_text(caption + '\n', encoding='utf8')
    replay(out, p, contract, cid)

    png = Q.png_report(paths['figure'], w, h, dpi)
    pdf = Q.pdf_report(paths['vector'], w, h,
                       [label(t) for t in [x, *ys]] + list(series if group else []))
    mark_objs = [{'panel': row[0], 'x': row[5], 'y': row[6]} for row in points]
    rb = Q.panel_vector_readback(Q._read_pdf(paths['vector']), mark_objs, axes_meta)
    limits = []
    if not png['ok'] or dpi < 300:
        limits.append('PNG size or resolution check failed')
    if pdf.get('skipped') or not pdf.get('fonts_embedded') or not pdf.get('size_ok') or pdf.get('missing_texts') or pdf.get('images'):
        limits.append('PDF checks incomplete or failed')
    if rb.get('skipped'):
        limits.append('PDF vector coordinate readback unavailable')
    elif not rb.get('ok'):
        limits.append('PDF vector coordinate readback failed')
    missing_units = [k for k in [x, *ys] if not units.get(k)]
    if missing_units:
        limits.append('unit not given in plan for: ' + ', '.join(missing_units))
    if p.get('include_significance'):
        limits.append('significance not evaluated')
    with paths['marks'].open(encoding='utf8', newline='') as f:
        actual = list(csv.DictReader(f))
    loc_rows = dict(zip(prov['locs'], rows))
    assert len(actual) == len(points)
    for mark in actual:
        row = loc_rows[int(mark['source_loc'])]
        if float(mark['x']) != float(row[head.index(x)]) or float(mark['y']) != float(row[head.index(mark['panel'])]):
            raise ValueError('marks/source mismatch')
    prov_out = {k: v for k, v in prov.items() if k not in ('source', 'locs')}
    prov_out['file'] = Path(src).name
    settings = {k: v for k, v in p.items() if k != 'input'}
    res = dict(
        case_id=cid,
        status='partial' if limits else 'ok',
        limitations=limits,
        settings=settings,
        cleaning=dict(excluded=dropped, missing_response=missing, retained_exact_repeats=True),
        definitions={'axes': [{'panel': m['panel'], 'x_label': m['x_label'], 'y_label': m['y_label'],
                               'x_unit': units.get(x, ''), 'y_unit': units.get(m['panel'], '')}
                              for m in axes_meta]},
        duplicates=0,
        missing=len(missing),
        dropped=len(dropped),
        sources=[prov_out, {'script': p['outputs']['script'],
                            'sha256': sha256(out / p['outputs']['script'])}],
        input={'file': Path(src).name, 'sha256': sha256(src), 'rows': prov['rows'],
               'format': prov['format'], 'header': head, 'encoding': prov.get('encoding'),
               'table': prov.get('table')},
        input_sha256=sha256(src),
        audit='audit.json',
        **p['outputs'],
    )
    qa = dict(png=png, pdf=pdf, pairs_checked=len(actual), axes=axes_meta,
              vector_readback=rb, duplicates=0, missing=len(missing), dropped=len(dropped),
              status=res['status'], limitations=list(limits))
    write_json(paths['qa'], qa)
    apply_contract_aliases(contract, res, out)
    cc = contract_check(contract, res, out)
    res['output_contract_check'] = cc
    if not cc['ok']:
        res['status'] = 'partial'
        res['limitations'].append('unresolved contract fields: ' + repr(cc))
    write_json(paths['qa'], {**qa, 'status': res['status'], 'limitations': res['limitations']})
    write_json(out / 'result.json', res)

    import audit as AUD
    rep = AUD.audit(src, out)
    write_json(out / 'audit.json', rep)
    res['audit_ok'] = rep['ok']
    res['audit_issues'] = rep['issues']
    if not rep['ok']:
        res['status'] = 'failed'
        res['limitations'].append('independent audit failed: ' + '; '.join(rep['issues'][:5]))
    write_json(out / 'result.json', res)
    qa.update(status=res['status'], limitations=res['limitations'])
    write_json(paths['qa'], qa)
    return int(res['status'] != 'ok')
