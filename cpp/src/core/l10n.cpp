// SPDX-License-Identifier: MIT
#include "core/l10n.h"

#include <QDir>
#include <QFileInfo>

namespace mbdsdr {
namespace core {

QString uiLanguageTag(const QString& setting) {
    const QString v = setting.trimmed().toLower();
    if (v.startsWith(QLatin1String("en"))) return QStringLiteral("en");
    if (v.startsWith(QLatin1String("ja"))) return QStringLiteral("ja");
    return QStringLiteral("zh_CN");   // 源语言：zh 前缀与一切未知值
}

QStringList qmSearchDirs(const QString& appDir) {
    QStringList dirs;
    if (!appDir.isEmpty()) {
        dirs << appDir + QStringLiteral("/i18n") << appDir;
#ifdef __APPLE__
        // macOS .app bundle：资源在 Contents/Resources，可执行文件在 Contents/MacOS。
        // 仅当真实存在 Resources 目录时才追加（普通开发树/测试路径不改变）。
        const QString resources = QDir::cleanPath(
            QDir(appDir).absoluteFilePath(QStringLiteral("../Resources")));
        if (QFileInfo(resources).isDir())
            dirs << resources + QStringLiteral("/i18n") << resources;
#endif
    }
    return dirs;
}

QString qmFileBase(const QString& tag) {
    if (tag == QLatin1String("en")) return QStringLiteral("mbdsdr_en");
    if (tag == QLatin1String("ja")) return QStringLiteral("mbdsdr_ja");
    return QString();   // 源语言：不装翻译器，tr() 直接回源文
}

} // namespace core
} // namespace mbdsdr
