package com.example.ui

import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontWeight
import com.example.data.FileKind
import com.example.ui.theme.CodeComment
import com.example.ui.theme.CodeDecorator
import com.example.ui.theme.CodeDefault
import com.example.ui.theme.CodeFunction
import com.example.ui.theme.CodeKeyword
import com.example.ui.theme.CodeNumber
import com.example.ui.theme.CodeString

object SyntaxHighlighter {

    private val pythonKeywords = Regex(
        """\b(async|await|def|class|from|import|return|if|elif|else|for|while|in|not|and|or|is|try|except|finally|with|as|raise|None|True|False|lambda|nonlocal|global|pass|break|continue|yield)\b"""
    )
    private val dockerKeywords = Regex(
        """\b(FROM|RUN|WORKDIR|COPY|ENV|CMD|EXPOSE|ENTRYPOINT|LABEL|ARG)\b"""
    )
    private val stringLiteral = Regex("""("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')""")
    private val numberLiteral = Regex("""\b\d+(\.\d+)?\b""")
    private val envAssignment = Regex("""^([A-Z0-9_]+)(=)(.*)$""")
    private val defName = Regex("""\b(def|class)\s+([A-Za-z_][A-Za-z0-9_]*)""")

    fun highlightLine(line: String, kind: FileKind): AnnotatedString {
        if (line.isBlank()) return AnnotatedString(line)
        return when (kind) {
            FileKind.PYTHON -> highlightPython(line)
            FileKind.ENV -> highlightEnv(line)
            FileKind.DOCKER -> highlightDocker(line)
            FileKind.MARKDOWN -> highlightMarkdown(line)
            FileKind.TEXT -> buildAnnotatedString {
                append(line)
                addStyle(SpanStyle(color = CodeDefault), 0, line.length)
            }
        }
    }

    private fun highlightPython(line: String): AnnotatedString = buildAnnotatedString {
        append(line)
        addStyle(SpanStyle(color = CodeDefault), 0, line.length)

        val trimmed = line.trimStart()
        if (trimmed.startsWith("#")) {
            addStyle(SpanStyle(color = CodeComment), 0, line.length)
            return@buildAnnotatedString
        }
        if (trimmed.startsWith("@")) {
            addStyle(SpanStyle(color = CodeDecorator), 0, line.length)
            return@buildAnnotatedString
        }
        if (trimmed.startsWith("\"\"\"") || trimmed.startsWith("'''")) {
            addStyle(SpanStyle(color = CodeString), 0, line.length)
            return@buildAnnotatedString
        }

        // Comment tail (naive check outside quotes)
        val commentIdx = findInlineComment(line)
        val codePart = if (commentIdx >= 0) line.substring(0, commentIdx) else line

        numberLiteral.findAll(codePart).forEach { match ->
            addStyle(SpanStyle(color = CodeNumber), match.range.first, match.range.last + 1)
        }
        pythonKeywords.findAll(codePart).forEach { match ->
            addStyle(
                SpanStyle(color = CodeKeyword, fontWeight = FontWeight.Medium),
                match.range.first,
                match.range.last + 1,
            )
        }
        defName.findAll(codePart).forEach { match ->
            val group = match.groups[2] ?: return@forEach
            addStyle(
                SpanStyle(color = CodeFunction, fontWeight = FontWeight.Medium),
                group.range.first,
                group.range.last + 1,
            )
        }
        stringLiteral.findAll(codePart).forEach { match ->
            addStyle(SpanStyle(color = CodeString), match.range.first, match.range.last + 1)
        }
        if (commentIdx >= 0) {
            addStyle(SpanStyle(color = CodeComment), commentIdx, line.length)
        }
    }

    private fun highlightEnv(line: String): AnnotatedString = buildAnnotatedString {
        append(line)
        addStyle(SpanStyle(color = CodeDefault), 0, line.length)
        if (line.trimStart().startsWith("#")) {
            addStyle(SpanStyle(color = CodeComment), 0, line.length)
            return@buildAnnotatedString
        }
        val match = envAssignment.matchEntire(line) ?: return@buildAnnotatedString
        val key = match.groups[1] ?: return@buildAnnotatedString
        val eq = match.groups[2] ?: return@buildAnnotatedString
        val value = match.groups[3] ?: return@buildAnnotatedString
        addStyle(SpanStyle(color = CodeKeyword, fontWeight = FontWeight.Medium), key.range.first, key.range.last + 1)
        addStyle(SpanStyle(color = CodeDecorator), eq.range.first, eq.range.last + 1)
        addStyle(SpanStyle(color = CodeString), value.range.first, value.range.last + 1)
    }

    private fun highlightDocker(line: String): AnnotatedString = buildAnnotatedString {
        append(line)
        addStyle(SpanStyle(color = CodeDefault), 0, line.length)
        if (line.trimStart().startsWith("#")) {
            addStyle(SpanStyle(color = CodeComment), 0, line.length)
            return@buildAnnotatedString
        }
        dockerKeywords.findAll(line).forEach { match ->
            addStyle(
                SpanStyle(color = CodeKeyword, fontWeight = FontWeight.Medium),
                match.range.first,
                match.range.last + 1,
            )
        }
        stringLiteral.findAll(line).forEach { match ->
            addStyle(SpanStyle(color = CodeString), match.range.first, match.range.last + 1)
        }
    }

    private fun highlightMarkdown(line: String): AnnotatedString = buildAnnotatedString {
        append(line)
        val trimmed = line.trimStart()
        when {
            trimmed.startsWith("#") -> addStyle(
                SpanStyle(color = CodeKeyword, fontWeight = FontWeight.Medium),
                0,
                line.length,
            )
            trimmed.startsWith("```") -> addStyle(SpanStyle(color = CodeDecorator), 0, line.length)
            trimmed.startsWith("- ") || trimmed.startsWith("* ") ->
                addStyle(SpanStyle(color = CodeString), 0, line.length)
            else -> addStyle(SpanStyle(color = CodeDefault), 0, line.length)
        }
    }

    private fun findInlineComment(line: String): Int {
        var inSingle = false
        var inDouble = false
        var escaped = false
        for (i in line.indices) {
            val ch = line[i]
            if (escaped) {
                escaped = false
                continue
            }
            if (ch == '\\') {
                escaped = true
                continue
            }
            if (ch == '\'' && !inDouble) inSingle = !inSingle
            if (ch == '"' && !inSingle) inDouble = !inDouble
            if (ch == '#' && !inSingle && !inDouble) return i
        }
        return -1
    }
}
