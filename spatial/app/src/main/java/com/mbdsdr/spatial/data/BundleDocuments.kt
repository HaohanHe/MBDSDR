package com.mbdsdr.spatial.data

import android.content.Context
import android.net.Uri
import android.provider.DocumentsContract

/** 通过 SAF 读取观测包目录内的文件，不把包内路径当成本机文件路径。 */
object BundleDocuments {
    private val DRIVE_PREFIX = Regex("^[A-Za-z]:")

    /** 只接受非空 POSIX 相对路径；宿主路径、反斜杠与目录穿越一律拒绝。 */
    fun isValidRelativePath(path: String): Boolean {
        if (path.isEmpty() || path.startsWith("/") || path.contains('\\') ||
            path.contains('\u0000') || DRIVE_PREFIX.containsMatchIn(path)
        ) {
            return false
        }
        return path.split('/').all { it.isNotEmpty() && it != "." && it != ".." }
    }

    /** 逐段查询目录子项；不存在、权限不足或 provider 异常时返回 null。 */
    fun resolve(context: Context, treeUri: Uri, relativePath: String): Uri? {
        if (!isValidRelativePath(relativePath)) return null
        return try {
            var documentId = DocumentsContract.getTreeDocumentId(treeUri)
            for (segment in relativePath.split('/')) {
                val parent = DocumentsContract.buildDocumentUriUsingTree(treeUri, documentId)
                val children = DocumentsContract.buildChildDocumentsUriUsingTree(
                    parent,
                    documentId,
                )
                documentId = findChildDocumentId(context, children, segment) ?: return null
            }
            DocumentsContract.buildDocumentUriUsingTree(treeUri, documentId)
        } catch (e: Exception) {
            null
        }
    }

    /** 读取包内 UTF-8 文本；I/O 异常或文件不存在时返回 null，不抛给 UI。 */
    fun readText(context: Context, treeUri: Uri, relativePath: String): String? {
        val uri = resolve(context, treeUri, relativePath) ?: return null
        return try {
            context.contentResolver.openInputStream(uri)?.bufferedReader(Charsets.UTF_8)
                ?.use { it.readText() }
        } catch (e: Exception) {
            null
        }
    }

    private fun findChildDocumentId(
        context: Context,
        childrenUri: Uri,
        displayName: String,
    ): String? {
        val projection = arrayOf(
            DocumentsContract.Document.COLUMN_DISPLAY_NAME,
            DocumentsContract.Document.COLUMN_DOCUMENT_ID,
        )
        return context.contentResolver.query(
            childrenUri,
            projection,
            null,
            null,
            null,
        )?.use { cursor ->
            val nameIndex = cursor.getColumnIndexOrThrow(
                DocumentsContract.Document.COLUMN_DISPLAY_NAME,
            )
            val idIndex = cursor.getColumnIndexOrThrow(
                DocumentsContract.Document.COLUMN_DOCUMENT_ID,
            )
            var found: String? = null
            while (cursor.moveToNext()) {
                if (cursor.getString(nameIndex) == displayName) {
                    found = cursor.getString(idIndex)
                    break
                }
            }
            found
        }
    }
}
