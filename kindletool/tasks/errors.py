"""Stable task outcomes, with presentation separated from technical diagnostics."""
from errno import EACCES, ENAMETOOLONG, ENOSPC, EPERM
from json import JSONDecodeError
import re

from .issues import EXITS, ISSUES, LABELS


def _size(n):
    if n < 1024:
        return f'{n} B'
    if n < 1024**2:
        return f'{n / 1024:.1f} KiB'
    return f'{n / 1024**2:.1f} MiB'


def _message(code, error, context):
    spec = ISSUES.get(code)
    default = spec.message if spec else '未识别的任务错误'
    message = error.get('message') or default
    if code == 'DEVICE_FULL':
        numbers = [context.get(k) for k in ('required_bytes', 'reserve_bytes', 'free_bytes')]
        if all(type(n) is int and n >= 0 for n in numbers):
            need, reserve, free = numbers
            shortage = max(0, need + reserve - free)
            context['shortfall_bytes'] = shortage
            return f'Kindle 还差 {_size(shortage)} 空间，传书需 {_size(need)}，预留 {_size(reserve)}，可用 {_size(free)}'
    if code == 'SELECTION_INVALID' and 'available_pages' in context:
        return f'{context.get("chapter", "该章")} 只有 {context["available_pages"]} 页，选择范围无效'
    if code == 'CHAPTER_TOO_LARGE' and context.get('chapter'):
        label = context['chapter']
        if context.get('limit') == 'pages' and 'pages' in context and 'max_pages' in context:
            return f'{label} 共 {context["pages"]} 页，每册上限为 {context["max_pages"]} 页'
        if context.get('limit') == 'bytes' and isinstance(context.get('max_bytes'), int):
            return f'{label} 超过每册 {_size(context["max_bytes"])} 的容量上限'
    if code == 'TAG_INCOMPLETE' and context.get('pending'):
        return f'还有 {context["pending"]} 个标签成员待核对'
    if code == 'CHAPTER_NOT_FOUND' and context.get('chapter'):
        return f'当前目录里找不到“{context["chapter"]}”'
    if code == 'CHAPTER_AMBIGUOUS' and isinstance(context.get('candidates'), list):
        return f'找到 {len(context["candidates"])} 个可能的目录项'
    if code == 'INPUT_MISSING' and context.get('field') == 'selection':
        return '找不到章节选择文件'
    if code == 'INVALID_OPTIONS':
        if context.get('missing_options'):
            return '缺少参数 ' + '、'.join(context['missing_options'])
        if context.get('reason') == 'conflict':
            return ' 和 '.join(context['options']) + ' 不能同时使用'
        if option := context.get('option'):
            return {'choice': f'{option} 的取值不受支持', 'missing_value': f'{option} 缺少参数值',
                    'integer': f'{option} 需要整数', 'unknown_option': f'无法识别选项 {option}'}.get(
                        context.get('reason'), message)
    if code == 'VERIFY_FAILED' and context.get('volume'):
        return f'第 {context["volume"]} 册的内容或书目信息与原回执不符'
    if code == 'VERIFY_FAILED' and context.get('reason'):
        return {'cover': '封面与原校验记录不一致', 'digest': '成品与原校验记录不一致',
                'page_order': 'PDF 页序或画面与原始记录不一致',
                'metadata': 'PDF 书目信息、页数或目录发生了变化',
                'epub_metadata': 'EPUB 书名、作者、系列或编号与请求不符',
                'epub_readback': 'EPUB 资源、正文或书目回读失败',
                'epub_cover': '无法从生成的 EPUB 读取封面',
                'calibre_records': 'Calibre 回读的书目、作者或链接与盘点不符',
                'database_copy': '复制后的 Calibre 数据库未通过校验',
                'readback': '设备回读与传书清单不一致',
                'receipt': '回执缺失、损坏或不属于这次任务'}.get(context['reason'], message)
    return message


def _progress(data):
    parts = []
    receipts = data.get('receipts') or {}
    for key, name in [('pdf', 'PDF'), ('native', '原生书'), ('usb', 'USB 回读')]:
        entry = receipts.get(key)
        if isinstance(entry, dict) and entry.get('count'):
            parts.append(f'{name} {entry["count"]} 册')
    if data.get('archived'):
        parts.append(f'已归档 {data["archived"]} 册')
    if data.get('tags') and receipts.get('tags'):
        parts.append('账号提交记录和成员总数已核对，实机显示待确认')
    if data.get('usb_released'):
        parts.append('本任务的 USB 步骤已结束')
    return '，'.join(parts)


def _normal_reply(data, stage):
    if data.get('locations'):
        parts = []
        for fmt, row in data['locations'].items():
            location = f'第 {row["volume"]} 册'
            if 'page' in row:
                location += f'第 {row["page"]} 页'
            else:
                location += f'目录第 {row["entry"]} 项'
            match = data.get('matches', {}).get(fmt, {})
            if match.get('kind') == 'range':
                location += f'（{match["label"]}的起始页）'
            parts.append(('PDF ' if fmt == 'pdf' else '原生书 ') + location)
        return '，'.join(parts) + '。'
    state = data.get('state')
    if state == 'running':
        total = data.get('total', 0)
        count = f' {data.get("done", 0)}/{total} {data.get("unit", "")}' if total else ''
        return '正在' + LABELS.get(stage, '处理任务') + count
    if state == 'planned':
        return '计划已保存。' + (data.get('next_action') or {}).get('message', '')
    if state == 'completed' and data.get('task_id'):
        progress = _progress(data)
        return f'已完成校验，{progress}。' if progress else '任务已结束，请核对对应回执。'
    return None


def enrich(data, stage=None):
    """Make a fresh reply for this snapshot, including older saved outcomes."""
    result = dict(data)
    error = data.get('error')
    if not error:
        if reply := _normal_reply(data, stage or data.get('stage')):
            result['reply'] = reply
        return result
    code = error['code']
    spec = ISSUES.get(code, ISSUES['INTERNAL_ERROR'])
    where = data.get('stage') or error.get('stage') or stage or 'cli'
    context = dict(error.get('context') or {})
    action = dict(data.get('next_action') or {})
    reason = _message(code, error, context).rstrip('。')
    action.setdefault('message', spec.hint)
    action.setdefault('owner', spec.owner)
    action.setdefault('action', spec.action)
    action.setdefault('retry', spec.retry)
    if context.get('reason') == 'invalid_arguments':
        action['retry'] = 'after_fix'
    result['next_action'] = action
    result['error'] = dict(error, category=spec.category, stage=where, message=reason, context=context)
    result['error'].setdefault('retryable', data.get('state') == 'retryable')
    fact = _progress(data)
    prefix = f'{fact}。' if fact else ''
    hint = action['message']
    label = LABELS.get(where, '任务')
    if data.get('total') and data.get('done') is not None and where != 'done':
        label += f' {data["done"]}/{data["total"]} {data.get("unit", "")}'.rstrip()
    result['reply'] = f'{prefix}【{label}】{reason}。{hint}'
    return result


class Problem(Exception):
    def __init__(self, code, detail='', **context):
        self.code = code
        self.detail = str(detail)[:500]
        self.context = context
        super().__init__(self.detail or code)

    def outcome(self):
        issue = ISSUES[self.code]
        hint = issue.hint
        if self.code == 'INVALID_OPTIONS':
            reason = self.context.get('reason')
            if reason == 'conflict':
                flags = self.context['options']
                if '--engine' in flags and '--no-upscale' in flags:
                    hint = '保留原图请去掉 --engine，要使用模型请去掉 --no-upscale。'
                elif '--engine' in flags and '--upscale' in flags:
                    hint = '指定模型已启用超分，去掉 --upscale 即可。'
                else:
                    hint = '请只保留其中一项。'
            elif self.context.get('choices'):
                hint = '可选值为 ' + '、'.join(map(str, self.context['choices'])) + '。'
            elif not reason and self.detail and re.search('[一-龥]', self.detail):
                hint = self.detail
        return {'state': issue.state, 'exit_code': EXITS[issue.state],
                'error': {'code': self.code, 'detail': self.detail or issue.message,
                          'retryable': issue.state == 'retryable', 'context': self.context},
                'next_action': {'owner': issue.owner, 'action': issue.action, 'message': hint}}


def explain(code):
    key = code.strip().upper()
    if key not in ISSUES:
        raise Problem('UNKNOWN_CODE')
    definition = ISSUES[key]
    retry = {'never': '先停止并核查', 'wait': '等待占用结束', 'after_fix': '排除原因后再试',
             'resume': '可按原范围续做', 'new_task': '修改参数后新建任务'}[definition.retry]
    owner = '需要用户处理' if definition.owner == 'user' else '可由助手处理'
    return dict(schema_version=1, state='completed', exit_code=0, code=key,
                issue={**definition._asdict(), 'exit_code': EXITS[definition.state]},
                reply=f'{key}  {definition.message}。{definition.hint}（{owner}，{retry}）')


class PipelineError(ValueError):
    """A converter can supply precise facts without encoding them in a log line."""
    def __init__(self, code, detail, **context):
        super().__init__(detail)
        self.problem = Problem(code, detail, **context)


def classify(exc, stage):
    """Prefer typed faults. Only older converters and device bridges need text matching."""
    if isinstance(exc, Problem):
        return exc
    if isinstance(exc, KeyboardInterrupt):
        return Problem('INTERRUPTED')
    message = str(exc)
    text = message.lower()
    if stage in ('tags', 'cleanup', 'verify_tags'):
        # Never put account responses or session material in a task or its progress events.
        if any(x in text for x in ('登录', 'login', 'sign in')):
            return Problem('ACCOUNT_LOGIN')
        if '账号命令' in text:
            return Problem('ACCOUNT_BUSY')
        if isinstance(exc, (ConnectionError, TimeoutError)) or any(
                x in text for x in ('超时', '中断', 'timeout', 'network', 'connection', '网络')):
            return Problem('ACCOUNT_IO')
        return Problem('VERIFY_FAILED' if stage == 'verify_tags' else 'TAG_INCOMPLETE', type(exc).__name__)
    if isinstance(exc, PipelineError):
        return exc.problem
    if isinstance(exc, (JSONDecodeError, KeyError)):
        if stage == 'status':
            return Problem('TASK_RECORD_INVALID')
        return Problem('VERIFY_FAILED', type(exc).__name__, reason='receipt')
    if isinstance(exc, ImportError):
        return Problem('DEPENDENCY_MISSING', type(exc).__name__)
    if isinstance(exc, OSError):
        win = getattr(exc, 'winerror', None)
        number = exc.errno
        details = {'errno': number, 'winerror': win}
        if win in (32, 33):
            return Problem('FILE_BUSY', **details)
        if number == ENOSPC or win in (39, 112):
            return Problem('DISK_FULL', **details)
        if number == ENAMETOOLONG or win == 206:
            return Problem('PATH_TOO_LONG', **details)
        if isinstance(exc, PermissionError) or number in (EACCES, EPERM) or win == 5:
            return Problem('ACCESS_DENIED', **details)
        if type(exc).__name__ == 'UnidentifiedImageError' or 'image file is truncated' in text:
            return Problem('PAGE_UNREADABLE')
        if isinstance(exc, FileNotFoundError) and stage.startswith('verify'):
            return Problem('VERIFY_FAILED', reason='receipt')
    if stage in ('usb', 'verify_usb') and any(
            token in text for token in ('failed usb readback', 'checksum', 'hash mismatch',
                                        'readback failed', '回读失败', '回读校验失败', '回读不一致')):
        return Problem('VERIFY_FAILED', reason='readback')
    if match := re.search(r'(\d+)\s*台\s*usb\s*kindle', text):
        count = int(match.group(1))
        if count != 1:
            return Problem('DEVICE_MULTIPLE' if count else 'DEVICE_MISSING', devices=count)
    for code, signals in (
        ('DEVICE_SERVICE', ('wpd 服务不可用',)),
        ('UPSCALE_MEMORY', ('out of device memory', 'vk_error_out_of_device_memory', 'cuda out of memory')),
        ('INPUT_EMPTY', ('no comic pages or packages',)),
        ('INPUT_FORMAT', ('use an image directory',)),
        ('INPUT_INCOMPLETE', ('incomplete download', 'incomplete or mismatched chapter', 'source group has missing')),
        ('PAGE_CONFLICT', ('same page number',)),
        ('PDF_NEEDS_IMAGES', ('desktop export expects image folders',)),
        ('PAGE_UNREADABLE', ('cannot identify image file', 'image file is truncated')),
        ('SELECTION_INVALID', ('each selection needs', 'a selection requires', 'selection label',
                               'selection repeats', 'select a single chapter directory')),
        ('DISK_FULL', ('no space left', 'disk full', '磁盘空间不足')),
        ('UPSCALE_FAILED', ('超分在第', 'vk_error')),
        ('UPSCALE_INVALID', ('超分结果尺寸', '变成了纯色')),
        ('DEPENDENCY_MISSING', ('bootstrap.py', 'no module named', '请安装 calibre', 'is missing. run')),
        ('DEVICE_CHANGED', ('another kindle', 'different device', '另一台', '设备不一致', 'connected kindle differs')),
        ('DEVICE_MISSING', ('connect one scribe', '文件传输')),
        ('DEVICE_FULL', ('insufficient kindle', '剩余空间不足', 'scribe lacks space')),
        ('DEVICE_BUSY', ('device.lock', '队列被其他命令', 'locking violation')),
        ('TASK_BUSY', ('already running', 'already in use', 'job is locked', 'working on this job')),
        ('OUTPUT_CONFLICT', ('occupies', '同名文件', 'output already exists')),
        ('CHAPTER_TOO_LARGE', ('chapter exceeds', 'exceeds the budget', 'exceeds the pdf')),
        ('INPUT_CHANGED', ('source files changed', 'input changed', 'page list changed',
                           'inputs or conversion', 'source directory changed', 'changed since',
                           'source file changed', 'page order changed')),
    ):
        if any(x in text for x in signals):
            return Problem(code, message.splitlines()[-1])
    if stage.startswith('verify') or 'checksum' in text or 'verification receipt' in text:
        return Problem('VERIFY_FAILED', message)
    if isinstance(exc, FileNotFoundError) and stage == 'plan':
        return Problem('INPUT_MISSING', message)
    code = {'plan': 'INVALID_INPUT', 'pdf': 'CONVERSION_FAILED', 'native': 'CONVERSION_FAILED', 'bind': 'CONVERSION_FAILED',
            'usb': 'DEVICE_IO', 'inventory': 'DEVICE_IO', 'archive': 'ARCHIVE_FAILED',
            'audit': 'DEVICE_DIFF'}.get(stage, 'INTERNAL_ERROR')
    return Problem(code, message if isinstance(exc, (OSError, ValueError)) else type(exc).__name__)
