"""Recover a pinned TSX grammar's false error on plain JSX text ampersands.

No source file is changed. Only error nodes inside JSX text are eligible; byte
positions remain identical, and the remaining grammar must parse without errors.
"""
from pathlib import Path
from unittest.mock import patch


def parse_text(content, extension='.tsx'):
    from tree_sitter import Language, Parser
    if extension == '.tsx':
        import tree_sitter_typescript
        grammar = tree_sitter_typescript.language_tsx()
    else:
        import tree_sitter_javascript
        grammar = tree_sitter_javascript.language()
    parser = Parser(Language(grammar))
    raw = content.encode('utf-8')
    tree = parser.parse(raw)
    positions = []
    pending = [tree.root_node]
    while pending:
        node = pending.pop()
        if node.is_missing:
            raise ValueError('TSX contains a missing syntax node')
        if node.is_error:
            if (node.parent is None or node.parent.type not in {'jsx_element', 'jsx_fragment'}
                    or raw[node.start_byte:node.start_byte + 1] != b'&'):
                raise ValueError('TSX error is not a plain JSX text ampersand')
            positions.append(node.start_byte)
        pending.extend(node.children)
    if not positions:
        raise ValueError('TSX fallback does not address this parse failure')
    normalized = bytearray(raw)
    for position in positions:
        normalized[position] = ord(' ')
    tree = parser.parse(bytes(normalized))
    if tree.root_node.has_error:
        raise ValueError('TSX remains invalid after JSX text normalization')
    return tree, sorted(positions)


def recover_file(config, file_path, module_name):
    from code2llm.core.file_analyzer import FileAnalyzer
    from code2llm.core.lang import js_analysis

    extension = Path(file_path).suffix.lower()
    if extension not in {'.tsx', '.jsx', '.js'}:
        return None
    content = Path(file_path).read_text(encoding='utf-8')
    raw = content.encode('utf-8')
    tree, positions = parse_text(content, extension)
    original_parse = js_analysis._parse

    def parse(value, ext):
        return tree if ext == extension and value == content else original_parse(value, ext)

    # Native extractors using _text still see the exact original text. Every
    # normalized character is ASCII and same-width, preserving all positions.
    def text(node):
        return raw[node.start_byte:node.end_byte].decode('utf-8') if node is not None else ''

    with patch.object(js_analysis, '_parse', parse), patch.object(js_analysis, '_text', text):
        result = FileAnalyzer(config, None).analyze_file(file_path, module_name)
    if not result.get('module'):
        return None
    return result, positions
