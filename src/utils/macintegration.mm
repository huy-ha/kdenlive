/*
    SPDX-FileCopyrightText: 2026 Kdenlive contributors
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#include "macintegration.h"

#include <QMenu>

#import <AppKit/AppKit.h>
#import <UniformTypeIdentifiers/UniformTypeIdentifiers.h>

namespace MacIntegration {

void disableSystemFullScreenMenuItem()
{
    // fullscreen-dup: Kdenlive provides its own Full Screen Mode action (Cmd+Shift+F)
    // registerDefaults is not persisted and is overridden by an explicit user default
    [[NSUserDefaults standardUserDefaults] registerDefaults:@{@"NSFullScreenMenuItemEverywhere" : @NO}];
}

void noteRecentDocument(const QUrl &url)
{
    // recent-docs
    if (!url.isLocalFile()) {
        return;
    }
    @autoreleasepool {
        NSURL *nsUrl = url.toNSURL();
        [[NSDocumentController sharedDocumentController] noteNewRecentDocumentURL:nsUrl];
    }
}

void revealInFinder(const QList<QUrl> &urls)
{
    // reveal-in-finder
    @autoreleasepool {
        NSMutableArray<NSURL *> *list = [NSMutableArray arrayWithCapacity:urls.size()];
        for (const QUrl &u : urls) {
            if (u.isLocalFile()) {
                [list addObject:u.toNSURL()];
            }
        }
        if (list.count > 0) {
            [[NSWorkspace sharedWorkspace] activateFileViewerSelectingURLs:list];
        }
    }
}

void setWindowsMenu(QMenu *menu)
{
    // cmd-m-window-menu
    if (menu == nullptr) {
        return;
    }
    NSMenu *nsMenu = menu->toNSMenu();
    if (nsMenu != nil) {
        [NSApp setWindowsMenu:nsMenu];
    }
}

void bringAllToFront()
{
    // cmd-m-window-menu
    [NSApp arrangeInFront:nil];
}

QList<QUrl> openFilesAndFolders(const QString &title, const QUrl &directory, const QStringList &extensions)
{
    // native-open-panel: QFileDialog cannot offer files and folders in one native panel, NSOpenPanel can
    QList<QUrl> result;
    @autoreleasepool {
        NSOpenPanel *panel = [NSOpenPanel openPanel];
        panel.title = title.toNSString();
        panel.message = title.toNSString();
        panel.canChooseFiles = YES;
        panel.canChooseDirectories = YES;
        panel.allowsMultipleSelection = YES;
        panel.resolvesAliases = YES;
        if (directory.isLocalFile()) {
            panel.directoryURL = directory.toNSURL();
        }
        NSMutableArray<UTType *> *types = [NSMutableArray array];
        for (const QString &pattern : extensions) {
            QString ext = pattern;
            if (ext.startsWith(QLatin1String("*."))) {
                ext.remove(0, 2);
            }
            if (ext.isEmpty() || ext.contains(QLatin1Char('*'))) {
                continue;
            }
            UTType *t = [UTType typeWithFilenameExtension:ext.toNSString()];
            if (t != nil && ![types containsObject:t]) {
                [types addObject:t];
            }
        }
        if (types.count > 0) {
            // folders stay selectable: canChooseDirectories is not affected by the content types
            [types addObject:UTTypeFolder];
            panel.allowedContentTypes = types;
        }
        if ([panel runModal] == NSModalResponseOK) {
            for (NSURL *u in panel.URLs) {
                result.append(QUrl::fromNSURL(u));
            }
        }
    }
    return result;
}

} // namespace MacIntegration
