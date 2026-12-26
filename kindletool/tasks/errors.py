"""Stable task outcomes. Legacy commands keep their original exit conventions."""
from errno import ENOSPC
from json import JSONDecodeError

EXITS = {'planned': 0, 'running': 0, 'completed': 0, 'waiting_for_input': 2,
         'waiting_for_device': 3, 'retryable': 4, 'blocked': 5, 'failed': 6}

# code -> state, owner, action, user-facing recommendation
ISSUES = {
    'INVALID_OPTIONS': ('waiting_for_input', 'agent', 'correct_options', '核对参数组合，查看 task run --help。'),
    'TASK_MISSING': ('waiting_for_input', 'agent', 'locate_task', '核对任务目录，或先创建计划。'),
    'TASK_BUSY': ('retryable', 'agent', 'watch', '已有任务在执行，请用 task watch 等待。'),
    'PLAN_CONFLICT': ('blocked', 'agent', 'new_task', '任务参数已固定。更换范围或处理方式请新建任务。'),
    'INPUT_MISSING': ('waiting_for_input', 'user', 'restore_input', '恢复原输入目录或选择正确的本机文件。'),
    'INPUT_CHANGED': ('blocked', 'user', 'check_input', '核对原件和章节顺序。更换输入请另建任务。'),
    'INVALID_INPUT': ('waiting_for_input', 'user', 'check_files', '检查输入格式、页图和章节选择。'),
    'CHAPTER_TOO_LARGE': ('waiting_for_input', 'agent', 'replan', '切分过长章节或调高分册预算，另建任务。'),
    'UPSCALE_FAILED': ('failed', 'agent', 'inspect_model', '检查超分模型、显存和失败批次，保留原图。'),
    'UPSCALE_INVALID': ('blocked', 'agent', 'check_pages', '超分输出尺寸或画面异常，核对模型和页图。'),
    'DEPENDENCY_MISSING': ('blocked', 'agent', 'doctor', '用插件入口运行 doctor 并补齐所需能力。'),
    'OUTPUT_CONFLICT': ('blocked', 'user', 'check_edition', '同名文件与计划冲突，核对版本后另选书名。'),
    'DISK_FULL': ('retryable', 'user', 'free_disk', '释放电脑磁盘空间后续做。'),
    'DEVICE_MISSING': ('waiting_for_device', 'user', 'connect_usb', '接回原 Scribe 并选择 USB 文件传输。'),
    'DEVICE_MULTIPLE': ('waiting_for_device', 'user', 'select_device', '请只连接目标 Scribe。'),
    'DEVICE_CHANGED': ('waiting_for_device', 'user', 'reconnect_original', '接回绑定的那台 Scribe。'),
    'DEVICE_FULL': ('waiting_for_device', 'user', 'free_device', '先腾出设备空间，预留回读余量。'),
    'DEVICE_BUSY': ('retryable', 'agent', 'wait_for_usb', '等待正在执行的 USB 命令结束后续做。'),
    'DEVICE_IO': ('retryable', 'user', 'check_usb', '检查线缆与文件传输模式，接回同一台设备续做。'),
    'DEVICE_DIFF': ('blocked', 'user', 'review_inventory', '盘点与批准范围不符，核对设备书目。'),
    'BOOK_NOT_FOUND': ('waiting_for_input', 'user', 'select_exact_book', '请按实机书目选择完整文件路径。'),
    'INDEX_MISSING': ('waiting_for_input', 'agent', 'check_task', '此任务还没有已验收的目录索引。'),
    'CHAPTER_NOT_FOUND': ('waiting_for_input', 'agent', 'check_chapter', '核对当前版本的完整目录项名。'),
    'CHAPTER_AMBIGUOUS': ('waiting_for_input', 'agent', 'select_chapter', '从候选项中选定完整目录标签再定位。'),
    'BOOK_PROTECTED': ('blocked', 'user', 'review_selection', '该书无法完整归档移出，请核对范围。'),
    'ARCHIVE_FAILED': ('blocked', 'agent', 'inspect_backup', '核对归档、附属资料和校验记录后再续做。'),
    'ACCOUNT_LOGIN': ('waiting_for_input', 'user', 'login', '请完成账号登录，再续做标签。'),
    'ACCOUNT_BUSY': ('retryable', 'agent', 'wait_for_account', '等待其他账号命令结束后续做。'),
    'ACCOUNT_IO': ('retryable', 'user', 'check_account', '检查账号连接后续做标签。'),
    'TAG_INCOMPLETE': ('blocked', 'agent', 'inspect_members', '标签成员无法确认，请核对回执和保留成员。'),
    'VERIFY_FAILED': ('blocked', 'agent', 'inspect_receipts', '核对成品、输入和回执，停止后续写入。'),
    'INTERRUPTED': ('retryable', 'agent', 'resume', '上次执行中断，可用 task resume 复核并续做。'),
    'CONVERSION_FAILED': ('failed', 'agent', 'inspect_conversion', '检查转换器、输入文件或分册预算。'),
    'INTERNAL_ERROR': ('failed', 'agent', 'inspect_error', '保留任务目录，检查失败阶段和错误类型。'),
}


class Problem(Exception):
    def __init__(self, code, detail='', **context):
        self.code = code
        self.detail = str(detail)[:500]
        self.context = context
        super().__init__(self.detail or code)

    def outcome(self):
        state, owner, action, hint = ISSUES[self.code]
        return {'state': state, 'exit_code': EXITS[state],
                'error': {'code': self.code, 'detail': self.detail or hint,
                          'retryable': state == 'retryable', 'context': self.context},
                'next_action': {'owner': owner, 'action': action, 'message': hint}}


def classify(exc, stage):
    """Translate diagnostics only at the legacy CLI boundary. Unknown failures stop."""
    if isinstance(exc, Problem):
        return exc
    if isinstance(exc, KeyboardInterrupt):
        return Problem('INTERRUPTED')
    if isinstance(exc, (JSONDecodeError, KeyError)):
        return Problem('VERIFY_FAILED', type(exc).__name__)
    if getattr(exc, 'errno', 0) == ENOSPC:
        return Problem('DISK_FULL')
    if isinstance(exc, ImportError):
        return Problem('DEPENDENCY_MISSING', type(exc).__name__)
    message = str(exc)
    text = message.lower()
    if stage in ('tags', 'cleanup'):
        # Account responses can contain private identifiers or session details.
        if any(x in text for x in ('登录', 'login', 'sign in')):
            return Problem('ACCOUNT_LOGIN')
        if '账号命令' in text:
            return Problem('ACCOUNT_BUSY')
        if any(x in text for x in ('超时', '中断', 'timeout', 'network', 'connection', '网络')):
            return Problem('ACCOUNT_IO')
        return Problem('TAG_INCOMPLETE', type(exc).__name__)
    for code, signals in (
        ('DISK_FULL', ('no space left', 'disk full', '磁盘空间不足')),
        ('UPSCALE_FAILED', ('超分在第', 'out of device memory', 'vk_error')),
        ('UPSCALE_INVALID', ('超分结果尺寸', '变成了纯色')),
        ('DEPENDENCY_MISSING', ('bootstrap.py', 'no module named', '请安装 calibre', 'is missing. run')),
        ('DEVICE_CHANGED', ('another kindle', 'different device', '另一台', '设备不一致', 'connected kindle differs')),
        ('DEVICE_MISSING', ('0 台 usb', 'connect one scribe', '文件传输', 'wpd 服务不可用')),
        ('DEVICE_FULL', ('insufficient kindle', '剩余空间不足', 'scribe lacks space')),
        ('DEVICE_BUSY', ('device.lock', '队列被其他命令', 'locking violation')),
        ('TASK_BUSY', ('already running', 'already in use', 'job is locked', 'working on this job')),
        ('OUTPUT_CONFLICT', ('occupies', '同名文件', 'output already exists')),
        ('CHAPTER_TOO_LARGE', ('chapter exceeds', 'exceeds the budget', 'exceeds the pdf')),
        ('INPUT_CHANGED', ('source files changed', 'input changed', 'page list changed',
                           'inputs or conversion', 'source directory changed', 'changed since',
                           'source file changed', 'page order changed')),
    ):
        if code == 'DEVICE_MISSING' and '台 usb' in text and ' 0 台' not in text:
            return Problem('DEVICE_MULTIPLE')
        if any(x in text for x in signals):
            return Problem(code, message.splitlines()[-1])
    if stage.startswith('verify') or 'checksum' in text:
        return Problem('VERIFY_FAILED', message)
    if isinstance(exc, FileNotFoundError) and stage == 'plan':
        return Problem('INPUT_MISSING', message)
    code = {'plan': 'INVALID_INPUT', 'pdf': 'CONVERSION_FAILED', 'native': 'CONVERSION_FAILED',
            'usb': 'DEVICE_IO', 'inventory': 'DEVICE_IO', 'archive': 'ARCHIVE_FAILED',
            'audit': 'DEVICE_DIFF'}.get(stage, 'INTERNAL_ERROR')
    return Problem(code, message if isinstance(exc, (OSError, ValueError)) else type(exc).__name__)
