package com.mbdsdr.spatial.net

import com.google.gson.JsonObject

/**
 * 动作边界：本层只校验信封/动作白名单，不知道 Activity、ECS 或传感器。
 * 未知动作、缺参数、尚未接入的动作一律 rejected；执行抛异常才是 failed。
 * 重投同一 command_id 返回首次结果，避免重试造成重复操作。
 */
fun interface HeadsetActionHandler {
    fun execute(command: HeadsetCommand): CommandOutcome
}

class HeadsetCommandProcessor(private val handler: HeadsetActionHandler) {
    private val completed = LinkedHashMap<String, CommandOutcome>()

    fun process(command: HeadsetCommand): CommandOutcome {
        synchronized(completed) { completed[command.commandId] }?.let { return it }
        val outcome = try {
            if (command.action !in SUPPORTED) {
                CommandOutcome.rejected("unsupported_action", "尚未实现动作 ${command.action}")
            } else {
                handler.execute(command)
            }
        } catch (e: CommandContractException) {
            CommandOutcome.rejected("invalid_arguments", e.message ?: "参数非法")
        } catch (e: Exception) {
            CommandOutcome.failed("execution_failed", e.message ?: e.javaClass.simpleName)
        }
        synchronized(completed) {
            completed[command.commandId] = outcome
            while (completed.size > MAX_COMPLETED) completed.remove(completed.keys.first())
        }
        return outcome
    }

    companion object {
        val SUPPORTED = setOf(
            HeadsetCommandProtocol.ACTION_POINT_TARGET,
            HeadsetCommandProtocol.ACTION_SELECT_SITE,
            HeadsetCommandProtocol.ACTION_START_PASS,
            HeadsetCommandProtocol.ACTION_OPEN_WORKBENCH,
        )
        private const val MAX_COMPLETED = 128
    }
}

fun HeadsetCommand.stringArgument(key: String): String {
    val value = arguments.get(key)
    if (value == null || !value.isJsonPrimitive || !value.asJsonPrimitive.isString) {
        throw CommandContractException("缺少字符串参数 $key")
    }
    return value.asString.also {
        if (it.isBlank() || it.length > 256) throw CommandContractException("参数 $key 为空或超长")
    }
}

fun HeadsetCommand.result(vararg values: Pair<String, Any?>): JsonObject = JsonObject().apply {
    addProperty("command_id", commandId)
    addProperty("action", action)
    values.forEach { (key, value) ->
        when (value) {
            null -> add(key, com.google.gson.JsonNull.INSTANCE)
            is Number -> addProperty(key, value)
            is Boolean -> addProperty(key, value)
            else -> addProperty(key, value.toString())
        }
    }
}
