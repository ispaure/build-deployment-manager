# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Project-declared delivery groups with selected options directly in place."""
from PySide6.QtWidgets import QCheckBox, QFormLayout, QGroupBox, QLabel, QVBoxLayout, QWidget
from PySide6.QtCore import Qt


def first_sentence(text):
    """The opening sentence of a description; the rest belongs in a tooltip."""
    text = ' '.join(text.split())
    for index, character in enumerate(text):
        if character in '.!?' and (index + 1 == len(text) or text[index + 1] == ' '):
            return text[:index + 1]
    return text


def subdued(label):
    """Commentary beside a choice: grey italics, quieter than the choice itself."""
    label.setStyleSheet('color: palette(placeholder-text); font-style: italic;')
    return label


def delivery_tab_label(category):
    return {'Mobile tester platforms': 'Tester delivery', 'Mobile dev devices': 'Development devices',
            'Mobile stores': 'Stores', 'Source releases': 'Source releases'}.get(category, category)


class DeliveryOptionsView(QWidget):
    """Own destination forms; configuration owns intent, selection and planning.

    Categories and platform headings share one scrolling form. Selecting a card
    reveals its existing control, without navigating through nested tab bars.
    """
    def __init__(self, capability, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        self.destination_checks, self.delivery_widgets = {}, []
        self.destination_options, self.destination_forms, self.destination_groups = {}, {}, {}
        self.delivery_categories, self.destination_categories = {}, {}
        self.delivery_platform_pages, self.platform_headings, self.destination_platforms = {}, {}, {}
        if not capability:
            note = QLabel('Integrated delivery is not declared by this project. Choose Project operation for its workflows.')
            note.setWordWrap(True)
            layout.addWidget(note)
            return

        def category(name, platforms):
            if name not in self.delivery_categories:
                group = QGroupBox(delivery_tab_label(name))
                # Headings on the page background, not nested cards inside the page.
                group.setFlat(True)
                body = QVBoxLayout(group)
                body.setSpacing(12)
                layout.addWidget(group)
                self.delivery_categories[name] = group, body
            body = self.delivery_categories[name][1]
            if len(platforms) == 1:
                platform = platforms[0]
                pages = self.delivery_platform_pages.setdefault(name, {})
                if platform not in pages:
                    page = QWidget()
                    rows = QVBoxLayout(page)
                    rows.setContentsMargins(0, 0, 0, 0)
                    rows.setSpacing(12)
                    heading = QLabel({'ios': 'iOS', 'android': 'Android'}.get(platform, platform))
                    # Below the category heading: grouped, but quieter than it.
                    heading.setStyleSheet('font-weight: 600; color: palette(placeholder-text);')
                    rows.addWidget(heading)
                    self.platform_headings[name, platform] = heading
                    body.addWidget(page)
                    pages[platform] = page, rows
                return pages[platform][1]
            return body

        order = {'Mobile tester platforms': 0, 'Mobile dev devices': 1, 'Mobile stores': 2, 'Source releases': 3}
        for name, row in sorted(capability.get('destinations', {}).items(),
                                key=lambda item: order.get(item[1].get('category'), 4)):
            group = QWidget()
            rows = QVBoxLayout(group)
            rows.setContentsMargins(0, 0, 0, 0)
            rows.setSpacing(8)
            control = QCheckBox(row['label'])
            control.setToolTip('Select to show options. Requires: ' + ', '.join(row['platforms']))
            self.destination_checks[name] = control
            rows.addWidget(control)
            options = QWidget()
            options.setAccessibleName(row['label'] + ' options')
            option_rows = QVBoxLayout(options)
            option_rows.setContentsMargins(24, 0, 0, 8)
            option_rows.setSpacing(8)
            description = row.get('description', '')
            requires = 'Requires: ' + ', '.join(row['platforms']) if row['platforms'] else ''
            # The platform heading already says where it runs; one sentence is enough here.
            explanation = subdued(QLabel(first_sentence(description)))
            explanation.setWordWrap(True)
            explanation.setTextFormat(Qt.TextFormat.PlainText)
            explanation.setToolTip(' '.join(filter(None, (description, requires))))
            explanation.setVisible(bool(explanation.text().strip()))
            option_rows.addWidget(explanation)
            form = QFormLayout()
            form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
            form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
            form.setVerticalSpacing(8)
            option_rows.addLayout(form)
            self.destination_options[name], self.destination_forms[name] = options, form
            self.destination_groups[name] = group
            rows.addWidget(options)
            label = row.get('category', 'Destinations')
            category(label, row.get('platforms', ())).addWidget(group)
            self.destination_categories[name] = label
            self.destination_platforms[name] = row['platforms'][0] if len(row['platforms']) == 1 else ''
            self.delivery_widgets.append(group)
        unavailable = []
        for row in capability.get('unavailable_destinations', []):
            name = row.get('category', 'Destinations')
            if name in self.delivery_categories:
                label = subdued(QLabel(row['label'] + ' · not available in this workflow'))
                label.setToolTip(row['reason'])
                label.setWordWrap(True)
                label.setTextFormat(Qt.TextFormat.PlainText)
                category(name, row.get('platforms', ())).addWidget(label)
            else:
                unavailable.append(row)
        if unavailable:
            # A whole box for destinations that cannot be chosen is noise; one quiet line remains.
            label = subdued(QLabel('Not available in this workflow: ' + ', '.join(row['label'] for row in unavailable)))
            label.setToolTip('\n'.join(row['label'] + ': ' + row['reason'] for row in unavailable))
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(label)
            self.unavailable_note = label
