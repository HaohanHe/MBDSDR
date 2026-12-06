package com.mbdsdr.spatial.net

import com.google.gson.Gson
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/** 电脑（issuer）与头显之间唯一的命令信封；不兼容版本必须拒绝。 */
object HeadsetCommandProtocol {
    const val SCHEMA = "mbdsdr.headset-command/1"
    const val ACTION_POINT_TARGET = "headset.point_target"
    const val ACTION_SELECT_SITE = "headset.select_site"
    const val ACTION_START_PASS = "headset.start_pass"
    const val ACTION_OPEN_WORKBENCH = "headset.open_workbench"

    fun parse(body: String): HeadsetCommand = try {
        val element = JsonParser.parseString(body)
        val obj = element as? JsonObject
            ?: throw CommandContractException("命令不是 JSON 对象")
        parse(obj)
    } catch (e: CommandContractException) {
        throw e
    } catch (e: Exception) {
        throw CommandContractException("命令 JSON 无法解析：${e.message}")
    }

    fun parse(obj: JsonObject): HeadsetCommand {
        if (obj.get("schema")?.asString != SCHEMA) {
            throw CommandContractException("不支持的命令 schema（需要 $SCHEMA）")
        }
        fun text(key: String): String {
            val value = obj.get(key)
            if (value == null || !value.isJsonPrimitive || !value.asJsonPrimitive.isString) {
                throw CommandContractException("命令缺少字符串字段 $key")
            }
            return value.asString.also { requireText(it, key) }
        }
        val id = text("command_id")
        val action = text("action")
        val args = obj.get("arguments")
        if (args == null || !args.isJsonObject) throw CommandContractException("arguments 必须是对象")
        val issuedPrimitive = obj.get("issued_at")
        if (issuedPrimitive == null || !issuedPrimitive.isJsonPrimitive ||
            !issuedPrimitive.asJsonPrimitive.isNumber) {
            throw CommandContractException("issued_at 必须是有限 Unix 秒数")
        }
        val issuedAt = issuedPrimitive.asDouble
        if (!issuedAt.isFinite() || issuedAt <= 0.0) {
            throw CommandContractException("issued_at 必须是有限正 Unix 秒数")
        }
        return HeadsetCommand(id, action, args.asJsonObject, issuedAt)
    }

    private fun requireText(value: String, field: String) {
        if (value.isBlank() || value.length > 128) {
            throw CommandContractException("$field 不能为空且不得超过 128 字符")
        }
    }

    fun encode(command: HeadsetCommand): String = JsonObject().apply {
        addProperty("schema", SCHEMA)
        addProperty("command_id", command.commandId)
        addProperty("action", command.action)
        add("arguments", command.arguments)
        addProperty("issued_at", command.issuedAt)
    }.let(Gson()::toJson)

    fun ack(commandId: String, outcome: CommandOutcome): JsonObject = JsonObject().apply {
        addProperty("command_id", commandId)
        addProperty("status", outcome.status.wire)
        add("result", outcome.result ?: JsonObject())
        if (outcome.error != null) {
            addProperty("error", ("${outcome.error.code}: ${outcome.error.message}").take(512))
        } else add("error", com.google.gson.JsonNull.INSTANCE)
    }
}

class CommandContractException(message: String) : IllegalArgumentException(message)

data class HeadsetCommand(
    val commandId: String,
    val action: String,
    val arguments: JsonObject,
    val issuedAt: Double,
)

enum class CommandStatus(val wire: String) {
    SUCCEEDED("succeeded"), REJECTED("failed"), FAILED("failed")
}
data class CommandError(val code: String, val message: String)
data class CommandOutcome(
    val status: CommandStatus,
    val result: JsonObject? = null,
    val error: CommandError? = null,
) {
    init {
        require((status == CommandStatus.SUCCEEDED) == (error == null)) { "成功与错误信封互斥" }
    }
    companion object {
        fun success(result: JsonObject = JsonObject()) = CommandOutcome(CommandStatus.SUCCEEDED, result)
        fun rejected(code: String, message: String) = CommandOutcome(
            CommandStatus.REJECTED, error = CommandError(code, message))
        fun failed(code: String, message: String) = CommandOutcome(
            CommandStatus.FAILED, error = CommandError(code, message))
    }
}

/**
 * 同一局域网 HTTP 通道。issuer 只能 POST /command；headset 只能轮询与 ACK。
 * 传输复用只读网关的传输实现与私有 IPv4 限制，token 不落盘。
 */
class HeadsetCommandClient(
    host: String,
    private val port: Int,
    private val token: String,
    role: String,
    private val transport: GatewayTransport = HttpGatewayTransport(),
) {
    init {
        require(role == "issuer" || role == "headset") { "命令角色只能是 issuer 或 headset" }
        require(token.isNotBlank()) { "命令通道必须携带配对 token" }
        require(port in 1..65535) { "命令端口必须在 1..65535" }
    }

    private val role = role
    private val host = privateIpv4Host(host)
    private val baseUrl = "http://$host:$port"

    fun issue(command: HeadsetCommand): JsonObject {
        checkRole("issuer")
        return decode(send("POST", "/command", HeadsetCommandProtocol.encode(command)))
    }

    suspend fun nextIo(sessionId: String): HeadsetCommand? = withContext(Dispatchers.IO) {
        next(sessionId)
    }

    suspend fun ackIo(sessionId: String, commandId: String, outcome: CommandOutcome): JsonObject =
        withContext(Dispatchers.IO) { ack(sessionId, commandId, outcome) }

    fun next(sessionId: String): HeadsetCommand? {
        checkRole("headset")
        requireSession(sessionId)
        val response = send("GET", "/command/next?session_id=" + URLEncoder.encode(sessionId, "UTF-8"), null)
        if (response.status == 204 && response.body.isBlank()) return null
        val obj = decode(response)
        if (obj.has("command") && obj.get("command").isJsonNull) return null
        val command = obj.get("command")?.takeIf { it.isJsonObject }?.asJsonObject ?: obj
        return HeadsetCommandProtocol.parse(command)
    }

    fun ack(sessionId: String, commandId: String, outcome: CommandOutcome): JsonObject {
        checkRole("headset")
        requireSession(sessionId)
        require(commandId.isNotBlank() && commandId.length <= 128) { "command_id 非法" }
        return decode(send("POST", "/command/ack", HeadsetCommandProtocol.ack(commandId, outcome).toString()))
    }

    private fun requireSession(sessionId: String) {
        require(sessionId.isNotBlank() && sessionId.length <= 128) { "session_id 不能为空或超过 128 字符" }
    }

    private fun checkRole(expected: String) {
        check(role == expected) { "当前角色 $role 不能执行该命令操作（需要 $expected）" }
    }

    private fun send(method: String, path: String, body: String?): GatewayResponse = try {
        transport.send(baseUrl + path, method, mapOf(
            "Content-Type" to "application/json",
            "Authorization" to "Bearer $token",
        ), body)
    } catch (e: DeviceGatewayException) {
        throw e
    } catch (e: Exception) {
        throw DeviceGatewayException("命令通道不可达：${e.message}")
    }

    private fun decode(response: GatewayResponse): JsonObject {
        val element = try { JsonParser.parseString(response.body) } catch (_: Exception) { null }
        val obj = if (element != null && element.isJsonObject) element.asJsonObject else null
        if (response.status in 200..299 && obj != null) return obj
        val reason = obj?.get("error")?.let { error ->
            if (error.isJsonObject) error.asJsonObject.get("message")?.asString
            else error.asString
        } ?: obj?.get("reason")?.asString ?: response.body
        throw DeviceGatewayException(
            "命令通道 HTTP ${response.status}: ${reason.ifBlank { "无错误说明" }}", response.status)
    }
}
